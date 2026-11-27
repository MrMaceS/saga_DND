"""Действия игрока: разбор текста, подтверждение, согласия, окрик и шёпот, шаги по зонам."""
import json
import logging
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.engine import async_session
from app.db.repositories import SessionRepository
from app.domain.errors import SagaError
from app.engine import abilities, content, map_state
from app.engine.dice_provider import get_roller
from app.engine.interrogation import InterrogationManager
from app.engine.scenario_loader import add_fact
from app.services import ability_use, world
from app.services.sync import atomic, hero_busy, publish, session_lock
from engine import rules

logger = logging.getLogger(__name__)

STAT_LABELS = {"strength": "Сила", "agility": "Ловкость", "wits": "Разум", "spirit": "Дух"}
ACTION_LABELS = {"investigate": "Исследовать", "sneak": "Осторожно перейти", "move": "Перейти", "wait": "Ждать",
                 "talk": "Сказать", "propose": "Попросить", "combat": "Ударить", "heal": "Перевязать",
                 "interrogate": "Допросить", "resurrect": "Воскресить", "use_item": "Использовать", "free_improvisation": "Свободное действие"}
# Всё, что не имеет собственного правила (готовка, трюки, предметы, ритуалы…), — «Да, и…» с проверкой 1d20.
FREE_TYPES = {"custom", "use_ability", "give_item", "build", "ritual", "rescue", "stealth",
              "free_improvisation"}
HEAL_MARKERS = ("травы", "припас", "бинт", "жгут", "кожа", "игла")


def has_heal_kit(inventory: list[str]) -> bool:
    joined = " ".join(inventory).lower()
    return any(m in joined for m in HEAL_MARKERS)


def _norm_type(atype: str | None) -> str:
    atype = atype or "free_improvisation"
    return "free_improvisation" if atype in FREE_TYPES else atype


def has_torch(inventory: list[str]) -> bool:
    return any("факел" in i.lower() for i in inventory)


def world_edge(scenario: dict[str, Any], inventory: list[str], alone: bool, with_partner: bool) -> tuple[bool, bool, list[str]]:
    """Условия мира добавляет сервер и выражает их только преимуществом или помехой.
    Темнота без факела даёт помеху, в одиночку на групповой задаче помеха, с напарником преимущество.
    Число игроков в сложность не входит."""
    tags: list[str] = []
    if (scenario.get("light") == "dark" or scenario.get("time") == "night") and not has_torch(inventory):
        tags.append("dark")
    if alone:
        tags.append("alone")
    if with_partner:
        tags.append("with_partner")
    adv, dis, reasons = rules.edge_from_tags(tags)
    if any(rules.armor_kind(i) == "heavy" for i in inventory):          # тяжёлая броня: помеха на все действия
        dis, reasons = True, [*reasons, "тяжёлая броня"]
    return adv, dis, reasons


KIND_BY_TYPE = {"combat": "combat", "sneak": "stealth", "interrogate": "social", "talk": "social",
                "investigate": "search"}


def check_kind_of(parsed: dict[str, Any]) -> str:
    """Вид проверки для пассивных даров и слабостей: из заявки (check_kind) или по типу действия; иначе «any»."""
    kind = parsed.get("check_kind")
    if kind in abilities.CHECK_KINDS and kind != "any":
        return kind
    return KIND_BY_TYPE.get(parsed.get("action_type") or "", "any")


def ability_extra(hero_id: str, hs: dict[str, Any], kind: str, activating_key: str | None = None
                  ) -> tuple[bool, bool, list[str]]:
    """Преимущество и помеха от способностей героя: дар и слабость, заряды, выдачи союзников, применяемая сейчас."""
    hero = content.heroes_catalog()[hero_id]
    p_adv, p_dis, p_why = abilities.passive_edge(hero, kind)
    s_adv, s_dis, s_why = abilities.state_edge(hs["abilities"], hero_id, kind,
                                                hero[activating_key] if activating_key else None)
    hurt = rules.wound_disadvantage(hs.get("wounds", []), kind)             # нога: движение, рука: атака
    shield = bool(kind == "defense" and hero.get("defense_advantage_item")
                  and any(i.lower() == hero["defense_advantage_item"] for i in hs["inventory"]))
    return (p_adv or s_adv or shield, p_dis or s_dis or bool(hurt),
            [*p_why, *s_why, *hurt, *(["щит"] if shield else [])])


def roll_edge(parsed: dict[str, Any], scenario: dict[str, Any], inventory: list[str], alone: bool = False,
              with_partner: bool = False, extra: tuple[bool, bool, list[str]] = (False, False, [])
              ) -> tuple[str | None, list[str]]:
    """Итог для проверки: режим кубика (преимущество, помеха или обычный) и причины словами.
    Заявка может дать преимущество (подготовка, инструмент), мир даёт темноту и помощь; они гасят друг друга."""
    world_adv, world_dis, reasons = world_edge(scenario, inventory, alone, with_partner)
    adv = bool(parsed.get("advantage")) or world_adv or extra[0]
    dis = bool(parsed.get("disadvantage")) or world_dis or extra[1]
    reasons = [*reasons, *extra[2]]
    if parsed.get("edge_reason"):
        reasons = [*reasons, str(parsed["edge_reason"])[:60]]
    return rules.resolve_mode(adv, dis), reasons


def roll_modifier(parsed: dict[str, Any], stats: dict[str, int], stat_key: str) -> int:
    """Модификатор к d20: характеристика; чистый d20 (pure_d20) идёт без неё. Раны дают помеху, а не штраф."""
    return 0 if parsed.get("pure_d20") else stats[stat_key]


def scale_payload(hero_id: str, hero_name: str, kind: str, label: str, roll: Any) -> dict[str, Any]:
    """Публичное событие броска по шкале: итоговое число, оба кубика и доля ответа (на Руке показывается итог)."""
    return {"hero_id": hero_id, "hero_name": hero_name, "kind": kind, "label": label, "natural": roll.natural,
            "dice": list(roll.dice), "mode": roll.mode, "modifier": roll.modifier, "total": roll.total,
            "dc": None, "share": roll.share, "outcome": roll.outcome.value}


def _fragment(line: str, share: float) -> str:
    """Неполно расслышанная реплика: доля текста по доле результата (обрывки, а не вырезанные факты)."""
    keep = max(8, int(len(line) * share))
    return line if keep >= len(line) else line[:keep].rstrip() + "…"


def _cross_link(scenario: dict[str, Any], a: str, b: str) -> bool:
    return any({l["from"], l["to"]} == {a, b} for l in scenario.get("cross_location_links", []))


async def build_context(db: AsyncSession, session: dict[str, Any], hero_id: str) -> dict[str, Any]:
    """Контекст интерпретатора: только то, что известно этому герою (+ сжатый слепок мира и 3 последние реплики)."""
    from app.services import resolve
    sid = session["id"]
    scenario = world.scenario_of(session)
    hs = await world.hero_row(db, sid, hero_id)
    visited = await world.visited_zones_hero(db, sid, hero_id)
    levels = await world.hero_task_levels(db, sid, hero_id)
    task_zones = {t["zone"] for t in scenario["tasks"] if levels.get(t["id"], 0) >= 1}
    visible = map_state.visible_zone_ids(visited | {hs["zone_id"]}, scenario["adjacency"], task_zones)
    heroes = content.heroes_catalog()
    others = []
    for h in await world.all_hero_rows(db, sid):
        if h["hero_id"] == hero_id:
            continue
        others.append({"id": h["hero_id"], "names": [heroes[h["hero_id"]]["name"].split()[0]],
                       "zone": h["zone_id"] if h["zone_id"] in visible else None, "dead": rules.is_dead(h["hp"])})
    enemies, captives = [], []
    for npc in await world.npc_rows(db, sid):      # видны только те, кто в зоне героя; уровень не раскрывается
        st = npc["state"]
        if st.get("zone") != hs["zone_id"] or st.get("state") in ("defeated", "dead", "fled"):
            continue
        if st.get("state") in ("captive", "captured", "restrained", "prisoner"):    # в том числе сдавшиеся враги
            captives.append({"id": npc["id"], "names": [npc["name"].split()[0], npc["id"]]})
        elif npc["attitude"] == "hostile" and st.get("kind") != "npc":
            enemies.append({"id": npc["id"], "name": npc["name"]})
    return {
        "hero_id": hero_id, "current_zone": hs["zone_id"], "zones": sorted(visible),
        "zone_names": {z: scenario["zone_names"][z] for z in visited},
        "zone_aliases": {z: scenario.get("zone_aliases", {}).get(z, []) for z in visible},
        "tasks": [{"id": t["id"], "level": levels[t["id"]], "zone": t["zone"],
                   "phrases": {int(k): v for k, v in t.get("chip_phrases", {}).items()}}
                  for t in scenario["tasks"] if levels.get(t["id"], 0) >= 1],
        "enemies": enemies, "captives": captives,
        "terrain": [t for t in scenario.get("terrain", []) if t["zone"] == hs["zone_id"]],
        "items": hs["inventory"], "abilities": abilities.summary_for_ai(heroes[hero_id], hs["abilities"], hs["hp"]),
        "others_in_scene": others,
        "world": await resolve.world_snapshot(db, session), "recent": await resolve.recent_lines(db, sid),
    }


async def _interpret(hero_id: str, raw_text: str, context: dict[str, Any]) -> dict[str, Any]:
    """Мгновенный локальный разбор для карточки «Я понял так». ИИ не вызывается: по заявкам всех игроков хода он отвечает
    один раз (запрос №1, app/services/turn_ai.py) и уточняет карточки, а испорченный разбор не мешает локальному."""
    from app.ai.local_interpreter import interpret_local
    return interpret_local(raw_text, context)


async def submit_text(sid: str, token: str, raw_text: str) -> dict[str, Any]:
    """Заявка свободным текстом. ИИ вызывается БЕЗ замка сессии; замок берётся только на запись черновика."""
    raw_text = " ".join(raw_text.split())[:300]
    if not raw_text:
        raise SagaError("action_unavailable", "Опишите, что делает герой")
    async with async_session() as db:                       # фаза A: только чтение
        session = await world.row(db, "SELECT * FROM game_session WHERE id = :s", s=sid)
        player = await SessionRepository(db).player_by_token(sid, token)
        if not session or not player or not player["hero_id"]:
            raise SagaError("forbidden", "У вас нет героя")
        if session["status"] != "playing":
            raise SagaError("invalid_state", "Сага ещё не началась")
        if player["turn_status"] in ("downed", "unconscious"):
            raise SagaError("action_unavailable", "Ты погиб и не можешь действовать. Можно шепнуть подсказку живым.")
        if session["round_phase"] != "declaring":
            raise SagaError("invalid_state", "Ход уже идёт: заявки принимаются, когда все бросили и защитились")
        hero_id = player["hero_id"]
        context = await build_context(db, session, hero_id)
    with hero_busy(sid, hero_id):
        parsed = await _interpret(hero_id, raw_text, context)        # фаза B: сеть, замка нет
        parsed["hero_id"] = hero_id
        async with session_lock(sid):                       # фаза C: короткая запись одной транзакцией
            async with async_session() as db:
                session = await world.row(db, "SELECT * FROM game_session WHERE id = :s", s=sid)
                scenario = world.scenario_of(session)
                hs = await world.hero_row(db, sid, hero_id)
                async with atomic(db):
                    card = await _make_card(db, session, scenario, hs, parsed, raw_text)
                    parsed["card"] = card
                    await db.execute(text("UPDATE action SET status = 'rejected' WHERE session_id = :s AND hero_id = :h "
                                          "AND status IN ('draft','confirmed')"), {"s": sid, "h": hero_id})
                    res = await db.execute(
                        text("INSERT INTO action (session_id, round_no, hero_id, raw_text, parsed_json, status) "
                             "VALUES (:s, :r, :h, :raw, :p, 'draft')"),
                        {"s": sid, "r": session["round_no"], "h": hero_id, "raw": raw_text,
                         "p": json.dumps(parsed, ensure_ascii=False)})
                    action_id = res.lastrowid
                    await db.execute(text("UPDATE player_binding SET turn_status = 'thinking' WHERE session_id = :s "
                                          "AND hero_id = :h AND turn_status IN ('idle','thinking','action_chosen',"
                                          "'awaiting_confirmation')"), {"s": sid, "h": hero_id})
                    payload = {"action_id": action_id, "raw_text": raw_text, "card": card}
                    await publish(db, sid, f"hero:{hero_id}", "action.recognized", payload)
    return payload


async def _make_card(db: AsyncSession, session: dict[str, Any], scenario: dict[str, Any],
                     hs: dict[str, Any], parsed: dict[str, Any], raw_text: str = "") -> dict[str, Any]:
    heroes = content.heroes_catalog()
    sid = session["id"]
    atype = _norm_type(parsed.get("action_type"))
    parsed["action_type"] = atype
    card: dict[str, Any] = {
        "action_type": atype, "label": ACTION_LABELS.get(atype, atype), "intent": parsed.get("intent"),
        "stat": STAT_LABELS.get(parsed.get("required_stat", ""), ""), "difficulty": None, "no_roll": True,
        "roll_required": False,
        "needs_clarification": bool(parsed.get("needs_clarification")),
        "clarifying_question": parsed.get("clarifying_question"), "is_possible": bool(parsed.get("is_possible", True)),
        "rejection_reason": parsed.get("rejection_reason"), "alternative": parsed.get("alternative"),
        "free_actions": parsed.get("free_actions", []), "mode": None, "edge_reasons": [],
        "consent_from": [{"hero_id": h, "name": heroes[h]["name"]} for h in parsed.get("needs_consent_from", [])
                         if h in heroes],
        "side_action": None, "target": None, "move_to": None, "target_enemy": None,
    }
    side = parsed.get("side_action")
    if side:
        card["side_action"] = {"type": side["type"], "target_hero": side["target_hero"],
                               "target_name": heroes.get(side["target_hero"], {}).get("name"),
                               "content": side.get("content")}

    def reject(reason: str, alt: str | None = "Осмотреться") -> dict[str, Any]:
        card.update(is_possible=False, rejection_reason=reason, alternative=alt)
        return card

    def rolled(dc: int | None, stat_key: str, mode: str | None = None, reasons: list[str] | None = None) -> dict[str, Any]:
        """dc задан только у боя и лечения (до шага 3); остальные проверки идут по шкале и показывают режим кубика."""
        card.update(difficulty=dc, no_roll=False, roll_required=True,
                    stat="" if (parsed.get("pure_d20") and dc is None) else STAT_LABELS[stat_key],
                    mode=mode, edge_reasons=reasons or [])
        return card

    if card["needs_clarification"] or not card["is_possible"]:
        return card

    current = hs["zone_id"]
    stat_key = parsed.get("required_stat", "wits")

    # --- способность героя: сервер проверяет доступность, цену, «раз за сцену» (раздел 7а) ---
    hero_tpl = heroes[hs["hero_id"]]
    zone_mates = [h["hero_id"] for h in await world.all_hero_rows(db, sid) if h["zone_id"] == current]
    ability_key, ability_err = ability_use.check_ability(hero_tpl, hs, parsed, allies_in_zone=zone_mates,
                                                         has_fire=_has_fire(scenario, current, hs["inventory"]))
    if ability_err:
        return reject(ability_err, "Осмотреться")
    parsed["ability_key"] = ability_key
    if ability_key:
        ab = hero_tpl[ability_key]
        card["ability"] = {"key": ability_key, "name": ab["name"], "cost_hp": ab.get("cost_hp", 0)}
        if ab.get("needs_roll", True) is False:           # способность сама и есть действие: проверки нет
            parsed["action_type"] = card["action_type"] = "use_ability"
            card.update(label=f"Способность: {ab['name']}", no_roll=True, roll_required=False)
            return card
    kind = check_kind_of(parsed)
    extra = ability_extra(hs["hero_id"], hs, kind, ability_key)

    # --- бой: живой враг в зоне, иначе обычная затея «Да, и…» ---
    if atype == "combat":
        from app.services import resolve
        enemy = await resolve.enemy_in_zone(db, sid, current, parsed.get("target_enemy"))
        if enemy is None and parsed.get("target_enemy"):
            return reject("Этого врага здесь нет.", "Осмотреться")
        if enemy is None:
            atype = parsed["action_type"] = card["action_type"] = "free_improvisation"
            card["label"] = ACTION_LABELS[atype]
        else:
            card["target_enemy"] = {"id": enemy["id"], "name": enemy["name"]}
            card["target"] = enemy["name"]
            card["capture"] = bool(parsed.get("capture"))
            parsed["target_enemy"] = enemy["id"]
            best = "strength" if hs["stats"]["strength"] >= hs["stats"]["agility"] else "agility"
            mode, reasons = roll_edge(parsed, scenario, hs["inventory"], False, False, extra)
            return rolled(None, best, mode, reasons)

    if atype == "interrogate":
        npc = await world.npc_row(db, sid, parsed.get("target_enemy") or "")
        if npc is None:
            for cand in await world.npc_rows(db, sid):
                st = cand["state"]
                if InterrogationManager.is_allowed(st.get("state", ""), st.get("zone", ""), current):
                    npc = cand
                    break
        st = npc["state"] if npc else {}
        if not npc or not InterrogationManager.is_allowed(st.get("state", ""), st.get("zone", ""), current):
            return reject("Здесь некого допрашивать.", "Осмотреться")
        parsed["target_enemy"] = npc["id"]
        card["target"] = npc["name"]
        from app.services.resolve import interrogation_setup
        plan = await interrogation_setup(db, session, hs, npc, parsed, raw_text)
        if plan["auto_levels"]:                              # рычаг и обычная тайна: ответ без броска (раздел 6)
            parsed["auto_interrogation"] = True
            card.update(no_roll=True, roll_required=False, label="Допрос: ответ без броска", leverage=plan["leverage"])
            return card
        mode, why = roll_edge({**parsed, "advantage": plan["adv"] or parsed.get("advantage"),
                               "disadvantage": plan["dis"] or parsed.get("disadvantage")}, scenario, hs["inventory"],
                              extra=ability_extra(hs["hero_id"], hs, "social", ability_key))
        return rolled(None, "spirit", mode, [*plan["reasons"], *why])

    if atype == "resurrect":
        dead_here = [h["hero_id"] for h in await world.all_hero_rows(db, sid)
                     if h["zone_id"] == current and rules.is_dead(h["hp"])]
        target_id = parsed.get("target_hero") or (dead_here[0] if len(dead_here) == 1 else None)
        target = await world.hero_row(db, sid, target_id) if target_id else None
        if not target or not rules.is_dead(target["hp"]):
            return reject("Воскрешать некого: нужен павший союзник рядом.", "Осмотреться")
        if target["zone_id"] != current:
            return reject("Павший лежит в другой зоне.", "Подойти ближе")
        if not rules.can_resurrect(hs["hp"]):
            return reject(f"Сил не хватит: воскрешение стоит {rules.RESURRECT_COST} хп.", "Перевязаться")
        parsed["target_hero"] = target_id
        card["target"] = heroes[target_id]["name"]
        mode, reasons = roll_edge(parsed, scenario, hs["inventory"], False, False,
                                  ability_extra(hs["hero_id"], hs, "ritual", ability_key))
        return rolled(None, "spirit", mode, reasons)

    if atype == "use_item":
        meta = hs["ai_items"].get((parsed.get("target_item") or "").lower())
        target_id = parsed.get("target_hero") or hs["hero_id"]
        if not meta or meta["kind"] != "medicine":
            atype = parsed["action_type"] = "free_improvisation"          # не лекарство: обычная затея с проверкой
        else:
            target = await world.hero_row(db, sid, target_id)
            if not target or target["zone_id"] != current or rules.is_dead(target["hp"]):
                return reject("Применять некому: раненого нет рядом.", "Подойти ближе")
            parsed["target_hero"] = target_id
            card.update(action_type="use_item", label=f"Использовать: {meta['name']}", no_roll=True, roll_required=False,
                        target=heroes[target_id]["name"], item=meta["name"], heal_hp=meta["heal_hp"])
            return card

    if atype == "heal":
        target_id = parsed.get("target_hero") or hs["hero_id"]
        target = await world.hero_row(db, sid, target_id)
        if not target or target["zone_id"] != current:
            return reject("Раненого нет рядом.", "Подойти ближе")
        if rules.is_dead(target["hp"]):
            return reject("Павшего не перевязывают: его можно воскресить.", "Воскресить")
        injuries = world.wound_objects(await world.wounds(db, sid, target_id))
        if not injuries:
            return reject("Нет раны, которую нужно перевязывать.", "Осмотреться")
        parsed["target_hero"] = target_id
        card["target"] = heroes[target_id]["name"]
        mode, reasons = roll_edge({**parsed, "disadvantage": parsed.get("disadvantage") or not has_heal_kit(hs["inventory"]),
                                   "edge_reason": parsed.get("edge_reason") or (None if has_heal_kit(hs["inventory"]) else "нет перевязки")},
                                  scenario, hs["inventory"], False, False, ability_extra(hs["hero_id"], hs, "craft", ability_key))
        return rolled(None, stat_key if stat_key in STAT_LABELS else "wits", mode, reasons)

    if atype == "free_improvisation":
        mode, reasons = roll_edge(parsed, scenario, hs["inventory"], False, bool(parsed.get("needs_consent_from")), extra)
        return rolled(None, stat_key if stat_key in STAT_LABELS else "wits", mode, reasons)

    if atype not in ("investigate", "sneak", "move", "wait", "talk", "propose"):
        return reject("Это действие пока недоступно в игре.")

    adjacency = scenario["adjacency"]
    zone = parsed.get("target_zone")
    if atype in ("investigate", "sneak", "move") and zone is None and parsed.get("target_task"):
        zone = next((t["zone"] for t in scenario["tasks"] if t["id"] == parsed["target_task"]), None)
    if zone:
        dist = rules.zone_distance(adjacency, current, zone)
        if dist is None or dist > 1:
            return reject("Туда не добраться за один ход.", "Подойти ближе")
        card["move_to"] = zone if dist == 1 else None
        card["cross_location"] = bool(dist == 1 and _cross_link(scenario, current, zone))
        visited = await world.visited_zones_hero(db, sid, hs["hero_id"])
        card["target"] = scenario["zone_names"][zone] if zone in visited else "незнакомое место"
    if parsed.get("target_task"):
        levels = await world.hero_task_levels(db, sid, hs["hero_id"])
        task = next((t for t in scenario["tasks"] if t["id"] == parsed["target_task"]), None)
        if task:
            card["target"] = task["levels"][levels[task["id"]]] if levels.get(task["id"], 0) >= 1 else card["target"]

    if atype == "investigate":
        task = _pick_task(scenario, parsed, zone or current)
        if task:
            alone = bool(task.get("group_bonus")) and not parsed.get("needs_consent_from")
            mode, reasons = roll_edge(parsed, scenario, hs["inventory"], alone,
                                      bool(parsed.get("needs_consent_from")) and bool(task.get("group_bonus")), extra)
            return rolled(None, parsed.get("required_stat", "wits"), mode, reasons)
    if atype == "propose" and not parsed.get("needs_consent_from"):
        return reject("Не понятно, кого просить.")
    return card


def _has_fire(scenario: dict[str, Any], zone: str, inventory: list[str]) -> bool:
    """Огонь или горн для способностей, которым он нужен: факел в рюкзаке или костёр и горн в зоне."""
    return has_torch(inventory) or any(t["zone"] == zone and t["type"] == "fire" for t in scenario.get("terrain", []))


async def announce(db: AsyncSession, session: dict[str, Any], line: str) -> None:
    """Короткая строка в общую ленту и в историю (применение способности)."""
    await publish(db, session["id"], "all", "narration.public", {"kind": "public", "round": session["round_no"], "text": line})
    await db.execute(text("INSERT INTO story_event (session_id, round_no, type, payload_json, public_text) "
                          "VALUES (:s, :r, 'narration', '{}', :t)"), {"s": session["id"], "r": session["round_no"], "t": line})


def _pick_task(scenario: dict[str, Any], parsed: dict[str, Any], zone: str) -> dict[str, Any] | None:
    tasks = scenario["tasks"]
    if parsed.get("target_task"):
        return next((t for t in tasks if t["id"] == parsed["target_task"]), None)
    return next((t for t in tasks if t["zone"] == zone), None)


async def confirm_action(db: AsyncSession, session: dict[str, Any], player: dict[str, Any], action_id: int) -> None:
    """«Я понял так — да»: бесплатные действия сразу, проверка ждёт кнопки «БРОСИТЬ 1d20» (без барьера для остальных)."""
    if session["status"] != "playing":
        raise SagaError("invalid_state", "Сага ещё не началась")
    if session["round_phase"] != "declaring":
        raise SagaError("invalid_state", "Ход уже идёт: ждём броски остальных")
    sid, hero_id = session["id"], player["hero_id"]
    row = await world.row(db, "SELECT * FROM action WHERE id = :i AND session_id = :s AND hero_id = :h",
                          i=action_id, s=sid, h=hero_id)
    if not row or row["status"] != "draft":
        raise SagaError("not_found", "Заявка не найдена")
    parsed = json.loads(row["parsed_json"])
    card = parsed["card"]
    if card["needs_clarification"] or not card["is_possible"]:
        raise SagaError("action_unavailable", card.get("rejection_reason") or "Заявку нужно уточнить")

    async with atomic(db):
        if parsed.get("ability_key"):                       # способность: проверка и цена в момент подтверждения
            hs = await world.hero_row(db, sid, hero_id)
            zone_mates = [h["hero_id"] for h in await world.all_hero_rows(db, sid) if h["zone_id"] == hs["zone_id"]]
            _, err = ability_use.check_ability(content.heroes_catalog()[hero_id], hs, parsed, allies_in_zone=zone_mates,
                                               has_fire=_has_fire(world.scenario_of(session), hs["zone_id"], hs["inventory"]))
            if err:
                raise SagaError("action_unavailable", err)
            await announce(db, session, await ability_use.activate(db, session, hero_id, parsed["ability_key"], parsed))
        # бесплатные действия выполняются сразу
        if parsed.get("side_action"):
            await communicate(db, session, hero_id, parsed["side_action"])
        if card["action_type"] == "talk":
            await speak(db, session, hero_id, parsed.get("free_actions", [None])[0] or parsed.get("intent", ""))
        for line in parsed.get("free_actions", []):
            if card["action_type"] != "talk" and line:
                await speak(db, session, hero_id, line)

        moved = False
        if card.get("move_to") and card["action_type"] in ("move", "sneak", "investigate"):
            await move_hero(db, session, hero_id, card["move_to"])
            moved = True
        parsed["moved"] = moved

        if not card.get("roll_required"):
            # без броска: шаг, ожидание, реплика, просьба; кровотечение берёт своё и за такое действие
            from app.services import resolve as _resolve
            await _resolve.bleed(db, sid, hero_id, await _resolve.bleeding_before_action(db, sid, hero_id))
            if card["action_type"] in ("interrogate", "use_item"):       # допрос без броска и лекарство выполняются сразу
                from app.services import turn_ai
                scenario = world.scenario_of(session)
                result = await _resolve.RESOLVERS[card["action_type"]](db, session, scenario, row, parsed, [hero_id])
                if result.get("no_roll"):
                    await announce(db, session, result["text"])
                else:
                    await turn_ai.store_outcome(db, session, await _resolve._engine_result(db, session, scenario, result), result)
            if card["action_type"] == "propose":
                heroes = content.heroes_catalog()
                for target in parsed.get("needs_consent_from", []):
                    await publish(db, sid, f"hero:{target}", "feed.message", {
                        "kind": "system", "round": session["round_no"],
                        "text": f"{heroes[hero_id]['name'].split()[0]} просит тебя: {parsed.get('intent', '')}"})
            await db.execute(text("UPDATE action SET status = 'resolved', parsed_json = :p WHERE id = :i"),
                             {"p": json.dumps(parsed, ensure_ascii=False), "i": action_id})
            await db.execute(text("UPDATE player_binding SET turn_status = 'action_chosen' WHERE session_id = :s AND hero_id = :h"),
                             {"s": sid, "h": hero_id})
            return

        parsed["consents"] = {h: "pending" for h in parsed.get("needs_consent_from", [])}
        await db.execute(text("UPDATE action SET status = 'confirmed', parsed_json = :p WHERE id = :i"),
                         {"p": json.dumps(parsed, ensure_ascii=False), "i": action_id})
        await db.execute(text("UPDATE player_binding SET turn_status = 'action_chosen' WHERE session_id = :s AND hero_id = :h"),
                         {"s": sid, "h": hero_id})
        heroes = content.heroes_catalog()
        for target in parsed["consents"]:
            await publish(db, sid, f"hero:{target}", "feed.message", {
                "kind": "system", "round": session["round_no"],
                "text": f"{heroes[hero_id]['name'].split()[0]} зовёт тебя: {parsed.get('intent', '')}"})


async def cancel_action(db: AsyncSession, session: dict[str, Any], player: dict[str, Any]) -> None:
    await db.execute(text("UPDATE action SET status = 'rejected' WHERE session_id = :s AND hero_id = :h "
                          "AND status IN ('draft','confirmed')"),
                     {"s": session["id"], "h": player["hero_id"]})
    await db.execute(text("UPDATE player_binding SET turn_status = 'idle' WHERE session_id = :s AND hero_id = :h "
                          "AND turn_status IN ('thinking','action_chosen','awaiting_confirmation','in_group_action')"),
                     {"s": session["id"], "h": player["hero_id"]})
    await db.commit()


async def consent_respond(db: AsyncSession, session: dict[str, Any], player: dict[str, Any], action_id: int,
                          accept: bool) -> None:
    sid, hero_id = session["id"], player["hero_id"]
    row = await world.row(db, "SELECT * FROM action WHERE id = :i AND session_id = :s AND status = 'confirmed'",
                          i=action_id, s=sid)
    if not row:
        raise SagaError("not_found", "Предложение не найдено")
    parsed = json.loads(row["parsed_json"])
    if parsed.get("consents", {}).get(hero_id) != "pending":
        raise SagaError("forbidden", "Это предложение не для вас")
    parsed["consents"][hero_id] = "accept" if accept else "decline"
    await db.execute(text("UPDATE action SET parsed_json = :p WHERE id = :i"),
                     {"p": json.dumps(parsed, ensure_ascii=False), "i": action_id})
    if accept:
        await db.execute(text("UPDATE action SET status = 'rejected' WHERE session_id = :s AND hero_id = :h "
                              "AND status IN ('draft','confirmed') AND id != :i"),
                         {"s": sid, "h": hero_id, "i": action_id})
        await db.execute(text("UPDATE player_binding SET turn_status = 'in_group_action' WHERE session_id = :s "
                              "AND hero_id = :h AND turn_status IN ('idle','thinking','action_chosen','awaiting_confirmation')"),
                         {"s": sid, "h": hero_id})
    await db.commit()
    heroes = content.heroes_catalog()
    name = heroes[hero_id]["name"].split()[0]
    await publish(db, sid, f"hero:{row['hero_id']}", "feed.message", {
        "kind": "system", "round": session["round_no"],
        "text": f"{name} {'идёт с тобой' if accept else 'отказывается'}."})


async def speak(db: AsyncSession, session: dict[str, Any], hero_id: str, line: str) -> None:
    """Реплика слышна только героям в той же зоне («Тебя слышат»)."""
    sid = session["id"]
    heroes = content.heroes_catalog()
    me = await world.hero_row(db, sid, hero_id)
    msg = {"kind": "speech", "round": session["round_no"], "from": hero_id,
           "text": f"{heroes[hero_id]['name'].split()[0]}: «{line}»"}
    for h in await world.all_hero_rows(db, sid):
        if h["zone_id"] == me["zone_id"]:
            await publish(db, sid, f"hero:{h['hero_id']}", "feed.message", msg)


async def communicate(db: AsyncSession, session: dict[str, Any], hero_id: str, side: dict[str, Any]) -> dict[str, Any]:
    """Шёпот (только своя зона, без броска) и окрик (Дух, один раз за раунд, основное действие не тратит)."""
    sid = session["id"]
    scenario = world.scenario_of(session)
    heroes = content.heroes_catalog()
    target = side["target_hero"]
    me = await world.hero_row(db, sid, hero_id)
    them = await world.hero_row(db, sid, target)
    myname = heroes[hero_id]["name"].split()[0]
    result = {"delivered": False}

    async def note(text_: str, hero: str = hero_id) -> None:
        await publish(db, sid, f"hero:{hero}", "feed.message", {"kind": "system", "round": session["round_no"], "text": text_})

    if not them or target == hero_id:
        await note("Некому это сказать.")
        return result
    if side["type"] == "whisper":
        if not rules.can_whisper(me["zone_id"], them["zone_id"]):
            await note("Шёпот не долетит: этот герой не рядом. Можно окликнуть.")
            return result
        fact_id = f"whisper:{uuid.uuid4().hex[:8]}"
        await add_fact(db, sid, fact_id, f"{myname} шепчет: «{side['content']}»", 1, "whisper",
                       session["round_no"], [hero_id, target])
        await publish(db, sid, f"hero:{target}", "feed.message", {
            "kind": "whisper", "round": session["round_no"], "text": f"{myname} шепчет тебе: «{side['content']}»"})
        await note(f"Ты шепчешь {heroes[target]['name'].split()[0]}: «{side['content']}»")
        return {"delivered": True}

    # окрик
    used = await world.row(db, "SELECT id FROM dice_roll WHERE session_id = :s AND hero_id = :h AND round_no = :r "
                               "AND kind = 'shout'", s=sid, h=hero_id, r=session["round_no"])
    if used:
        await note("Окликнуть можно только один раз за раунд.")
        return result
    distance = rules.zone_distance(scenario["adjacency"], me["zone_id"], them["zone_id"])
    if distance is None or distance < 1:
        await note("Окрик нужен для другой зоны. Тому, кто рядом, можно прошептать.")
        return result
    gift = heroes[hero_id]["gift"]
    if gift["effect"] == "auto_success" and "shout" in gift["applies_to"] and distance == 1:   # «Голос вождя»
        await publish(db, sid, f"hero:{target}", "feed.message", {
            "kind": "shout", "round": session["round_no"], "text": f"{myname} кричит: «{side['content']}»"})
        await note("Тебя услышали: голос вождя слышен без усилий.")
        return {"delivered": True}
    dis = rules.shout_disadvantage(distance, scenario.get("time") == "night")
    p_adv, p_dis, _ = abilities.passive_edge(heroes[hero_id], "shout")
    mode = rules.resolve_mode(p_adv, dis or p_dis)
    spirit = me["stats"]["spirit"]
    roll = get_roller().roll_scale(spirit, mode)
    await db.execute(
        text("INSERT INTO dice_roll (session_id, round_no, hero_id, kind, stat, natural, modifier, difficulty, outcome, "
             "natural2, mode) VALUES (:s, :r, :h, 'shout', 'spirit', :n, :m, 0, :o, :n2, :md)"),
        {"s": sid, "r": session["round_no"], "h": hero_id, "n": roll.natural, "m": spirit, "o": roll.outcome.value,
         "n2": roll.dice[1] if len(roll.dice) > 1 else None, "md": mode})
    await db.commit()
    await publish(db, sid, "all", "roll.public", scale_payload(hero_id, heroes[hero_id]["name"], "shout",
                                                               "Окрик (Дух)", roll))
    heard = rules.is_success(roll.outcome)
    if heard:
        line = side["content"] if roll.outcome == rules.Outcome.FULL else _fragment(side["content"], roll.share)
        await publish(db, sid, f"hero:{target}", "feed.message", {
            "kind": "shout", "round": session["round_no"], "text": f"{myname} кричит: «{line}»"})
        await note("Тебя услышали.")
    else:
        await note("Крик потонул в ночи: никто не расслышал.")
    return {"delivered": heard}


async def arrive(db: AsyncSession, session: dict[str, Any], hero_id: str, zone: str) -> None:
    """Герой вошёл в зону: она открывается ему и всем, а первое посещение локации запускает её часы."""
    sid = session["id"]
    scenario = world.scenario_of(session)
    loc = content.zone_to_location(scenario)[zone]
    await db.execute(text("INSERT OR IGNORE INTO hero_zone_visit (session_id, hero_id, zone_id) VALUES (:s, :h, :z)"),
                     {"s": sid, "h": hero_id, "z": zone})
    await db.execute(text("UPDATE zone_state SET visited = 1 WHERE session_id = :s AND zone_id = :z"), {"s": sid, "z": zone})
    await db.execute(text("UPDATE location SET visited_by_any = 1, discovered = 1 WHERE session_id = :s AND id = :l"),
                     {"s": sid, "l": loc})
    await db.execute(text("UPDATE hero_state SET zone_id = :z, location_id = :l, pending_zone = NULL "
                          "WHERE session_id = :s AND hero_id = :h"), {"s": sid, "h": hero_id, "z": zone, "l": loc})
    await db.commit()


async def move_hero(db: AsyncSession, session: dict[str, Any], hero_id: str, zone: str) -> str:
    """Свободный шаг в соседнюю зону. В Free-Flow герой приходит сразу, без ожидания конца раунда."""
    sid = session["id"]
    scenario = world.scenario_of(session)
    hs = await world.hero_row(db, sid, hero_id)
    if zone == hs["zone_id"]:
        return "stay"
    if zone not in scenario["adjacency"].get(hs["zone_id"], []):
        raise SagaError("action_unavailable", "Туда нельзя пройти за один шаг")
    zone_loc = content.zone_to_location(scenario)
    if zone_loc[zone] != hs["location_id"]:
        heroes = await world.all_hero_rows(db, sid)
        occupied = {h["location_id"] for h in heroes}
        last = sum(1 for h in heroes if h["location_id"] == hs["location_id"]) == 1
        if not rules.can_open_location(occupied, zone_loc[zone], leaving_last=last):
            raise SagaError("action_unavailable", "Все 5 мест заняты. Сначала кто-то должен вернуться")
    await arrive(db, session, hero_id, zone)
    return "moved"
