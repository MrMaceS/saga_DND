"""Free-Flow: разрешение заявок без раундового барьера.

Поток: заявка -> карточка «Я понял так» -> игрок сам жмёт «БРОСИТЬ 1d20» -> результат сразу применяется
к миру одной транзакцией. Долгие вызовы ИИ (диктор) идут ВНЕ замка сессии, поэтому остальные игроки
в это время свободно действуют и бросают кубики.
"""
import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import abilities, content, dice_provider
from app.engine import combat as combat_rules
from app.engine.dice_provider import get_roller
from app.engine.interrogation import InterrogationManager
from app.engine.scenario_loader import add_fact
from app.services import ability_use, actions, death, world
from app.services.sync import publish
from engine import rules

logger = logging.getLogger(__name__)

FAILS = rules.FAILURES


# ----------------------------------------------------------------- вспомогательное
async def _fresh(db: AsyncSession, sid: str) -> dict[str, Any]:
    return await world.row(db, "SELECT * FROM game_session WHERE id = :s", s=sid)


async def turn_status_of(db: AsyncSession, sid: str, hero_id: str) -> str:
    row = await world.row(db, "SELECT turn_status FROM player_binding WHERE session_id = :s AND hero_id = :h", s=sid, h=hero_id)
    return row["turn_status"] if row else "idle"


async def apply_wound(db: AsyncSession, session: dict[str, Any], hero_id: str, severity: rules.Severity,
                      part: rules.BodyPart) -> None:
    """Накладывает рану; тяжёлая кровоточит (-5 хп за действие), пока её не перевяжут."""
    bleeding = int(severity == rules.Severity.HEAVY)
    await db.execute(text("INSERT INTO injury (session_id, hero_id, body_part, side, severity, cells, bleeding, round_no) "
                          "VALUES (:s, :h, :p, :side, :sev, 1, :b, :r)"),
                     {"s": session["id"], "h": hero_id, "p": part.value,
                      "side": "right" if part == rules.BodyPart.ARM else None, "sev": severity.value, "b": bleeding,
                      "r": session["round_no"]})


async def lose_hp(db: AsyncSession, sid: str, hero_id: str, amount: int) -> int:
    """Отнимает хп (не ниже 0). На нуле герой гибнет и лежит (раздел 9)."""
    row = await world.row(db, "SELECT hp FROM hero_state WHERE session_id = :s AND hero_id = :h", s=sid, h=hero_id)
    new = max(0, row["hp"] - amount)
    await db.execute(text("UPDATE hero_state SET hp = :hp WHERE session_id = :s AND hero_id = :h"),
                     {"hp": new, "s": sid, "h": hero_id})
    if new == 0 and row["hp"] > 0:                       # гибель: герой лежит, намёк бога показывается один раз
        await db.execute(text("UPDATE player_binding SET turn_status = 'downed' WHERE session_id = :s AND hero_id = :h"),
                         {"s": sid, "h": hero_id})
        await death.register_death(db, sid, hero_id)
    return new


async def hurt_hero(db: AsyncSession, session: dict[str, Any], hero_id: str, damage: int) -> list[str]:
    """Удар по герою: хп, а при сильном ударе рана (часть тела по d6; тяжёлая кровоточит). Возвращает эффекты."""
    if damage <= 0:
        return []
    effects = [f"hero hit: -{damage}"]
    severity = rules.wound_severity_for_damage(damage)
    if severity is not None:
        part = rules.body_part_from_d6(get_roller().roll_d6())
        await apply_wound(db, session, hero_id, severity, part)
        effects.append(f"injury: {part.value}, {severity.value}")
    if await lose_hp(db, session["id"], hero_id, damage) == 0:
        effects.append("hero dead")
    return effects


async def bleeding_before_action(db: AsyncSession, sid: str, hero_id: str) -> int:
    """Сколько хп унесёт кровотечение после этого действия: по ранам, что были до него."""
    return rules.bleeding_loss(world.wound_objects(await world.wounds(db, sid, hero_id)))


async def bleed(db: AsyncSession, sid: str, hero_id: str, loss: int) -> bool:
    """Кровотечение за действие. True, если героя оно свалило."""
    return loss > 0 and await lose_hp(db, sid, hero_id, loss) == 0


async def announce_line(db: AsyncSession, session: dict[str, Any], line: str) -> None:
    await actions.announce(db, session, line)


async def _record_scale(db: AsyncSession, session: dict[str, Any], hero_id: str, kind: str, stat: str,
                        roll: Any, label: str) -> None:
    """Бросок по шкале: пишется выбранный кубик, второй кубик (если был), режим и исход; на Стол уходит итог."""
    heroes = content.heroes_catalog()
    await db.execute(
        text("INSERT INTO dice_roll (session_id, round_no, hero_id, kind, stat, natural, modifier, difficulty, outcome, "
             "natural2, mode) VALUES (:s, :r, :h, :k, :st, :n, :m, 0, :o, :n2, :md)"),
        {"s": session["id"], "r": session["round_no"], "h": hero_id, "k": kind, "st": stat, "n": roll.natural,
         "m": roll.modifier, "o": roll.outcome.value, "n2": roll.dice[1] if len(roll.dice) > 1 else None,
         "md": roll.mode})
    await publish(db, session["id"], "all", "roll.public",
                  actions.scale_payload(hero_id, heroes[hero_id]["name"], kind, label, roll))


def replace_outcome(roll: Any, outcome: rules.Outcome) -> Any:
    from dataclasses import replace
    return replace(roll, outcome=outcome)


async def _checked_roll(db: AsyncSession, session: dict[str, Any], scenario: dict[str, Any], hero_id: str,
                        hs: dict[str, Any], parsed: dict[str, Any], kind: str, stat_key: str, *, alone: bool,
                        partner: bool, label: str, stat_override: str | None = None,
                        roll_kind: str = "check") -> tuple[Any, dict[str, bool]]:
    """Проверка по шкале с учётом способностей: их преимущество, ступень выше, погашение зарядов и цена выданных
    союзнику преимуществ. Возвращает бросок (исход уже усилен) и усиление."""
    from dataclasses import replace
    extra = actions.ability_extra(hero_id, hs, kind)
    mode, _ = actions.roll_edge(parsed, scenario, hs["inventory"], alone, partner, extra)
    modifier = actions.roll_modifier(parsed, hs["stats"], stat_key)
    roll = get_roller().roll_scale(modifier, mode)
    if roll.outcome in rules.FAILURES and (source := await ability_use.take_reroll(db, session["id"])):
        base = dice_provider.base_roller()                  # «Руна судьбы»: провал перебрасывается настоящими кубиками
        roll = base.roll_scale(modifier, mode)
        await announce_line(db, session, f"«{source}»: провал героя {content.heroes_catalog()[hero_id]['name'].split()[0]} брошен заново.")
    boost = abilities.boost_of(hs["abilities"], hero_id, kind)
    boosted = abilities.apply_boost(roll.outcome, boost)
    if boosted != roll.outcome:
        roll = replace(roll, outcome=boosted)
    await _record_scale(db, session, hero_id, roll_kind, stat_override or stat_key, roll, label)
    await ability_use.finish_check(db, session, hero_id, roll.outcome)
    return roll, boost


async def _bump_clock(db: AsyncSession, sid: str, clock_id: str, delta: int, *, spare_last: bool = False) -> int:
    """spare_last: давление от провала никогда не закрывает часы, последнее деление заполняет только тик."""
    row = await world.row(db, "SELECT filled, segments FROM clock WHERE session_id = :s AND id = :c", s=sid, c=clock_id)
    target = row["filled"] + delta
    if spare_last and delta > 0:
        target = min(target, max(row["filled"], row["segments"] - 1))
    new = max(0, min(row["segments"], target))
    await db.execute(text("UPDATE clock SET filled = :f WHERE session_id = :s AND id = :c"), {"f": new, "s": sid, "c": clock_id})
    return new - row["filled"]


async def _threat_clock(db: AsyncSession, sid: str) -> str | None:
    """Самые «горячие» неразрешённые часы активных локаций: именно они реагируют на провалы."""
    active = await world.active_locations(db, sid)
    live = [c for c in await world.clock_rows(db, sid)
            if c["location_id"] in active and not c["resolved"] and c["filled"] < c["segments"]]
    if not live:
        return None
    return max(live, key=lambda c: c["filled"] / c["segments"])["id"]


async def _fail_pressure(db: AsyncSession, sid: str, scenario: dict[str, Any], delta: int) -> dict[str, int]:
    clock_id = await _threat_clock(db, sid)
    if clock_id is None or delta == 0:
        return {}
    applied = await _bump_clock(db, sid, clock_id, delta, spare_last=delta > 0)
    return {clock_id: applied} if applied else {}


def _clock_phrases(scenario: dict[str, Any], changed: dict[str, int]) -> list[str]:
    meta = {c["id"]: c for c in scenario["clocks"]}
    return [meta[c]["change_phrase"] for c, d in changed.items() if d > 0 and meta.get(c, {}).get("change_phrase")]


def _result(hero_id: str, intent: str, outcome: str, **extra: Any) -> dict[str, Any]:
    base = {"hero_id": hero_id, "participants": [hero_id], "intent": intent, "outcome": outcome, "revealed": [],
            "effects": [], "clocks_changed": {}}
    base.update(extra)
    return base


# --------------------------------------------------------------------- исследование
async def _resolve_investigate(db: AsyncSession, session: dict[str, Any], scenario: dict[str, Any],
                               action: dict[str, Any], parsed: dict[str, Any], participants: list[str]) -> dict[str, Any]:
    sid, hero_id = session["id"], action["hero_id"]
    heroes = content.heroes_catalog()
    name = heroes[hero_id]["name"].split()[0]
    hs = await world.hero_row(db, sid, hero_id)
    zone = hs["zone_id"]
    task = (next((t for t in scenario["tasks"] if t["id"] == parsed.get("target_task")), None)
            or next((t for t in scenario["tasks"] if t["zone"] == zone), None))
    if task is None or task["zone"] != zone:
        return {"hero_id": hero_id, "no_roll": True, "participants": participants,
                "text": f"{name} осматривается, но не находит ничего примечательного."}

    levels = await world.hero_task_levels(db, sid, hero_id)
    current = levels.get(task["id"], 0)
    stat_key = parsed.get("required_stat", "wits")
    group = bool(task.get("group_bonus"))
    roll, boost = await _checked_roll(db, session, scenario, hero_id, hs, parsed, actions.check_kind_of(parsed), stat_key,
                                      alone=group and len(participants) == 1, partner=group and len(participants) > 1,
                                      label=f"{actions.STAT_LABELS[stat_key]} · {task['title'] if current >= 2 else 'проверка'}")
    if boost["fail_hurts"] and roll.outcome == rules.Outcome.FAIL:      # «Ва-банк»: провал всегда с последствием
        roll = replace_outcome(roll, rules.Outcome.CRITICAL_FAIL)

    table = scenario["rolls"].get(task["id"], {}).get("outcomes", {}).get(roll.outcome.value, {})
    gain = rules.levels_revealed(roll.share, max(task["levels"]))   # неполный ответ: меньше уровней, текст не режется
    new_level = rules.raise_level(current, gain)
    revealed: list[str] = []
    for lvl in range(current + 1, new_level + 1):
        revealed.append(task["levels"][lvl])
        await add_fact(db, sid, f"task:{task['id']}:{lvl}", task["levels"][lvl], lvl, "own_action",
                       session["round_no"], participants)
    for h in participants:  # общие знания участников совместного действия
        for lvl in range(1, new_level + 1):
            await db.execute(text("INSERT OR IGNORE INTO fact_known_by (session_id, fact_id, hero_id) VALUES (:s, :f, :h)"),
                             {"s": sid, "f": f"task:{task['id']}:{lvl}", "h": h})
    if new_level > current:
        await db.execute(text("UPDATE task SET public_level = MAX(public_level, :l) WHERE session_id = :s AND id = :t"),
                         {"l": new_level, "s": sid, "t": task["id"]})
        closes = task.get("closes_clock_at_level")
        if closes and new_level >= closes and task.get("ignored_clock"):
            await db.execute(text("UPDATE clock SET resolved = 1 WHERE session_id = :s AND id = :c"),
                             {"c": task["ignored_clock"], "s": sid})

    effects: list[str] = list(table.get("effects", []))
    for item_id in table.get("items", []):
        defn = scenario.get("item_defs", {}).get(item_id, {"name": item_id, "kind": "item"})
        if defn["kind"] == "clue":
            await add_fact(db, sid, f"clue:{item_id}", defn["text"], 1, "own_action", session["round_no"], participants)
            revealed.append(defn["text"])
        else:
            inv = (await world.hero_row(db, sid, hero_id))["inventory"]
            inv.append(defn["name"])                      # лимита слотов нет (раздел 10)
            await db.execute(text("UPDATE hero_state SET inventory_json = :i WHERE session_id = :s AND hero_id = :h"),
                             {"i": json.dumps(inv, ensure_ascii=False), "s": sid, "h": hero_id})
            revealed.append(f"Ты находишь: {defn['name']}.")

    clocks_changed: dict[str, int] = {}
    for clock_id, delta in table.get("clocks", {}).items():
        applied = await _bump_clock(db, sid, clock_id, delta, spare_last=roll.outcome in FAILS)
        if applied:
            clocks_changed[clock_id] = applied

    for effect in list(effects):
        if effect == "torch_out":
            inv = (await world.hero_row(db, sid, hero_id))["inventory"]
            inv = [i for i in inv if "факел" not in i.lower()]
            await db.execute(text("UPDATE hero_state SET inventory_json = :i WHERE session_id = :s AND hero_id = :h"),
                             {"i": json.dumps(inv, ensure_ascii=False), "s": sid, "h": hero_id})
        elif effect == "light_wound_first_hero_in_zone":
            await apply_wound(db, session, hero_id, rules.Severity.LIGHT, rules.BodyPart.ARM)
            effects.append("injury: right arm, light")
    return _result(hero_id, parsed.get("intent", ""), roll.outcome.value, participants=participants, task_id=task["id"],
                   revealed=revealed, effects=effects, clocks_changed=clocks_changed, natural=roll.natural,
                   share=roll.share)


# --------------------------------------------------------------- свободная импровизация
async def _resolve_free(db: AsyncSession, session: dict[str, Any], scenario: dict[str, Any], action: dict[str, Any],
                        parsed: dict[str, Any], participants: list[str]) -> dict[str, Any]:
    """«Да, и…»: любая затея допустима, сервер выбирает характеристику, исход решает бросок по шкале."""
    sid, hero_id = session["id"], action["hero_id"]
    hs = await world.hero_row(db, sid, hero_id)
    stat_key = parsed.get("required_stat", "wits")
    if parsed.get("auto_success"):                         # ИИ счёл затею пустяком, сервер согласился: без броска
        return _result(hero_id, parsed.get("intent", ""), rules.Outcome.FULL.value, effects=[], natural=0,
                       participants=participants, share=1.0)
    roll, boost = await _checked_roll(db, session, scenario, hero_id, hs, parsed, actions.check_kind_of(parsed), stat_key,
                                      alone=False, partner=len(participants) > 1,
                                      label=f"{actions.STAT_LABELS[stat_key]} · затея")
    if boost["fail_hurts"] and roll.outcome == rules.Outcome.FAIL:      # «Ва-банк»: провал всегда с последствием
        roll = replace_outcome(roll, rules.Outcome.CRITICAL_FAIL)
        parsed = {**parsed, "high_stakes": True}
    effects: list[str] = []
    changed: dict[str, int] = {}
    out = roll.outcome
    if out == rules.Outcome.CRITICAL_FAIL and parsed.get("high_stakes"):
        # беда только на натуральной 1 и когда на кону что-то серьёзное (раздел 4); обычный провал дешёвый
        changed = await _fail_pressure(db, sid, scenario, 2)
        part = rules.body_part_from_d6(get_roller().roll_d6())
        await apply_wound(db, session, hero_id, rules.Severity.LIGHT, part)
        effects.append(f"injury: {part.value}, light")
    elif roll.natural == 20:                          # натуральная 20: удача отодвигает угрозу
        clock_id = await _threat_clock(db, sid)
        if clock_id:
            applied = await _bump_clock(db, sid, clock_id, -1)
            if applied:
                changed = {clock_id: applied}
    return _result(hero_id, parsed.get("intent", ""), out.value, effects=effects, clocks_changed=changed,
                   natural=roll.natural, participants=participants, share=roll.share)


# --------------------------------------------------------------------------- бой
def _enemy_public(npc: dict[str, Any]) -> dict[str, Any]:
    st = npc["state"]
    return {"id": npc["id"], "name": npc["name"], "kind": st.get("kind"), "zone": st.get("zone"),
            "status": st.get("state"),
            "condition": combat_rules.condition_of(st["hp"], st["hp_max"]) if "hp" in st else None,
            "hp_pct": combat_rules.hp_percent(st["hp"], st["hp_max"]) if "hp" in st else None}


async def enemy_in_zone(db: AsyncSession, sid: str, zone: str, enemy_id: str | None = None) -> dict[str, Any] | None:
    for npc in await world.npc_rows(db, sid):
        st = npc["state"]
        if npc["attitude"] != "hostile" or st.get("state") in ("defeated", "dead", "fled", "captive"):
            continue                                  # сдавшийся (captive) не цель удара, его можно допросить
        if st.get("zone") == zone and (enemy_id is None or npc["id"] == enemy_id):
            return npc
    return None


async def _resolve_combat(db: AsyncSession, session: dict[str, Any], scenario: dict[str, Any], action: dict[str, Any],
                          parsed: dict[str, Any], participants: list[str]) -> dict[str, Any]:
    """Удар героя: урон = атака × доля результата. Враг на ногах бьёт в ответ, герой защищается тем же правилом."""
    sid, hero_id = session["id"], action["hero_id"]
    hs = await world.hero_row(db, sid, hero_id)
    if await turn_status_of(db, sid, hero_id) in ("downed", "unconscious"):
        return {"hero_id": hero_id, "no_roll": True, "participants": participants,
                "text": "Герой погиб и не может драться."}
    enemy = await enemy_in_zone(db, sid, hs["zone_id"], parsed.get("target_enemy"))
    if enemy is None:
        return {"hero_id": hero_id, "no_roll": True, "participants": participants,
                "text": "Враг успел исчезнуть из виду: бить некого."}
    st = enemy["state"]
    hero = content.heroes_catalog()[hero_id]
    stat_key = "strength" if hs["stats"]["strength"] >= hs["stats"]["agility"] else "agility"
    capture = bool(parsed.get("capture"))
    roll, boost = await _checked_roll(db, session, scenario, hero_id, hs, {**parsed, "action_type": "combat"}, "combat",
                                      stat_key, alone=False, partner=False,
                                      label=f"{'Пленить' if capture else 'Удар'} · {enemy['name']}", roll_kind="attack")
    effects: list[str] = []
    st["state"] = "engaged" if st.get("state") not in ("captive", "defeated") else st["state"]
    attack = rules.hero_attack(hero.get("weapon"), hero["attack"], hs["inventory"], world.found_attacks(hs))
    damage = rules.damage_dealt(attack, roll.share)
    if boost.get("damage_x2"):                                   # «Ярость»: двойной удар
        damage *= 2
    if damage > 0:
        effects += combat_rules.hit_enemy(st, damage, capture)
    changed: dict[str, int] = {}
    if roll.outcome == rules.Outcome.CRITICAL_FAIL and parsed.get("high_stakes"):
        changed = await _fail_pressure(db, sid, scenario, 1)      # давление на часы только на нат.1 при серьёзной ставке
    st["last_attacker"] = hero_id                                # в фазе защиты он первая цель ответного удара
    await world.save_npc_state(db, sid, enemy["id"], st)
    return _result(hero_id, parsed.get("intent", ""), roll.outcome.value, effects=effects, clocks_changed=changed,
                   natural=roll.natural, participants=participants, share=roll.share,
                   enemy=_enemy_public({**enemy, "state": st}))


async def defend_hero(db: AsyncSession, session: dict[str, Any], scenario: dict[str, Any], hero_id: str,
                      enemy: dict[str, Any], *, bonuses: bool = True) -> dict[str, Any]:
    """Защита от удара врага (фаза защиты): проверка по шкале, урон = атака врага × (1 − доля защиты).
    Результат сразу виден числом. Без бонусов (герой пропустил ход, ушёл): чистый d20 и характеристика."""
    sid = session["id"]
    st = enemy["state"]
    hs = await world.hero_row(db, sid, hero_id)
    stat_key = "agility" if hs["stats"]["agility"] >= hs["stats"]["strength"] else "strength"
    label = f"Защита · {enemy['name']}"
    if bonuses:
        roll, _ = await _checked_roll(db, session, scenario, hero_id, hs, {"action_type": "defense", "check_kind": "defense"},
                                      "defense", stat_key, alone=False, partner=False, label=label, roll_kind="defense")
    else:
        roll = get_roller().roll_scale(hs["stats"][stat_key], None)
        await _record_scale(db, session, hero_id, "defense", stat_key, roll, label + " (без бонусов)")
    damage = rules.damage_taken(st["attack"], roll.share)
    effects = [f"blow dodged: {enemy['name']}"] if damage == 0 else await hurt_hero(db, session, hero_id, damage)
    hp = (await world.hero_row(db, sid, hero_id))["hp"]
    heroes = content.heroes_catalog()
    line = (f"{enemy['name']} бьёт {heroes[hero_id]['name'].split()[0]}: " + ("тот уходит от удара" if damage == 0 else "удар попадает"))
    await db.execute(text("INSERT INTO story_event (session_id, round_no, type, payload_json, public_text) "
                          "VALUES (:s, :r, 'defense', '{}', :t)"), {"s": sid, "r": session["round_no"], "t": line})
    await publish(db, sid, "all", "defense.result", {
        "hero_id": hero_id, "hero_name": heroes[hero_id]["name"].split()[0], "enemy": enemy["name"], "damage": damage,
        "hp": hp, "outcome": roll.outcome.value, "share": roll.share, "natural": roll.natural, "total": roll.total,
        "dice": list(roll.dice), "mode": roll.mode, "bonuses": bonuses})
    return {"damage": damage, "effects": effects, "hp": hp}


# ------------------------------------------------------------------------- допрос
def _method_of(raw_text: str) -> str:
    low = (raw_text or "").lower()
    if any(w in low for w in ("пытк", "пытаю", "пытать", "выпыт", "бью", "жгу")):
        return "torture"
    if any(w in low for w in ("сдел", "обещ", "освобод", "награ")):
        return "deal"
    if any(w in low for w in ("угрож", "запуг", "давл")):
        return "threaten"
    return "persuade"


async def interrogation_setup(db: AsyncSession, session: dict[str, Any], hs: dict[str, Any], npc: dict[str, Any],
                              parsed: dict[str, Any], raw_text: str) -> dict[str, Any]:
    """Как пойдёт допрос (общий разбор для карточки и разрешения): рычаг, слои правды, бросок нужен или нет, с помехой ли."""
    st = npc["state"]
    known = await world.rows(db, "SELECT fact_id FROM fact_known_by WHERE session_id = :s AND hero_id = :h",
                             s=session["id"], h=hs["hero_id"])
    leverage_count = int(any(r["fact_id"].startswith("clue:") for r in known)) + int(bool(parsed.get("leverage")))
    reveals = InterrogationManager.reveals(st)
    done = int(st.get("revealed_level", 0))
    unyielding = bool(st.get("unyielding"))
    method = _method_of(raw_text)
    adv, dis, reasons = InterrogationManager.edge_for(method, leverage_count > 0)
    hard = InterrogationManager.roll_is_hard(done, reveals, unyielding)
    if hard:
        dis = True
        reasons = [*reasons, "упрямый пленный" if unyielding else "тайна важная"]
    return {"reveals": reveals, "done": done, "method": method, "leverage": leverage_count, "adv": adv, "dis": dis,
            "reasons": reasons, "auto_levels": InterrogationManager.auto_levels(done, reveals, leverage_count, unyielding)}


async def _resolve_interrogation(db: AsyncSession, session: dict[str, Any], scenario: dict[str, Any],
                                 action: dict[str, Any], parsed: dict[str, Any], participants: list[str]) -> dict[str, Any]:
    sid, hero_id = session["id"], action["hero_id"]
    hs = await world.hero_row(db, sid, hero_id)
    npc = await world.npc_row(db, sid, parsed.get("target_enemy") or "")
    st = npc["state"] if npc else {}
    if not npc or not InterrogationManager.is_allowed(st.get("state", ""), st.get("zone", ""), hs["zone_id"]):
        return {"hero_id": hero_id, "no_roll": True, "participants": participants,
                "text": "Допрашивать здесь некого."}
    plan = await interrogation_setup(db, session, hs, npc, parsed, action.get("raw_text", ""))
    reveals, done, method = plan["reveals"], plan["done"], plan["method"]
    effects: list[str] = []
    changed: dict[str, int] = {}
    attitude = None
    if plan["auto_levels"]:                                  # рычаг и обычная тайна: ответ без броска
        level, outcome, natural, share = plan["auto_levels"][-1], rules.Outcome.FULL, 0, 1.0
        effects.append("leverage works: no roll")
    else:
        roll, _boost = await _checked_roll(
            db, session, scenario, hero_id, hs,
            {**parsed, "advantage": plan["adv"] or parsed.get("advantage"),
             "disadvantage": plan["dis"] or parsed.get("disadvantage"), "pure_d20": False},
            "social", "spirit", alone=False, partner=False, label=f"Допрос · {npc['name']}")
        level = InterrogationManager.reveal_level(roll.outcome, max(reveals) if reveals else 3)
        outcome, natural, share = roll.outcome, roll.natural, roll.share
        if outcome == rules.Outcome.CRITICAL_FAIL:   # дешёвый провал ничего не ломает, натуральная 1 озлобляет
            attitude = "hostile" if method in ("torture", "threaten") else None
            changed = await _fail_pressure(db, sid, scenario, 1 if method == "torture" else 0)
            effects.append("prisoner shuts down")
    revealed: list[str] = []
    for lvl in range(done + 1, level + 1):
        line = reveals.get(lvl, {}).get("text")
        if line:
            revealed.append(line)
            await add_fact(db, sid, f"interrogation:{npc['id']}:{lvl}", line, lvl, "interrogation",
                           session["round_no"], participants)
    st["revealed_level"] = max(done, level)
    await world.save_npc_state(db, sid, npc["id"], st, attitude)
    return _result(hero_id, parsed.get("intent", ""), outcome.value, revealed=revealed, effects=effects,
                   clocks_changed=changed, natural=natural, participants=participants, share=share)


# ------------------------------------------------------------------------ предметы от ИИ
async def _resolve_use_item(db: AsyncSession, session: dict[str, Any], scenario: dict[str, Any], action: dict[str, Any],
                            parsed: dict[str, Any], participants: list[str]) -> dict[str, Any]:
    """Лекарство от ИИ: лечит 10-30 хп без броска, всегда с побочным эффектом (помеха на следующее действие); предмет тратится."""
    sid, hero_id = session["id"], action["hero_id"]
    hs = await world.hero_row(db, sid, hero_id)
    name = (parsed.get("target_item") or "").lower()
    meta = hs["ai_items"].get(name)
    target_id = parsed.get("target_hero") or hero_id
    target = await world.hero_row(db, sid, target_id)
    if not meta or meta["kind"] != "medicine" or not target or target["zone_id"] != hs["zone_id"] \
            or rules.is_dead(target["hp"]):
        return {"hero_id": hero_id, "no_roll": True, "participants": participants, "text": "Это сейчас не применить."}
    before = target["hp"]
    after = await ability_use.change_hp(db, sid, target_id, int(meta["heal_hp"]))
    state = abilities.normalized(target["abilities"])
    state["penalty"] = meta["side_effect"]
    await ability_use.save_state(db, sid, target_id, state)
    inv = [i for i in hs["inventory"] if i != meta["name"]]
    await db.execute(text("UPDATE hero_state SET inventory_json = :i WHERE session_id = :s AND hero_id = :h"),
                     {"i": json.dumps(inv, ensure_ascii=False), "s": sid, "h": hero_id})
    await db.execute(text("UPDATE ai_item SET used = 1 WHERE id = :i"), {"i": meta["id"]})
    return _result(hero_id, parsed.get("intent", ""), rules.Outcome.FULL.value,
                   effects=[f"healed: +{after - before}", f"side effect: {meta['side_effect']}"],
                   natural=0, participants=participants, target_hero=target_id, share=1.0)


# --------------------------------------------------------------------------- лечение
async def _resolve_heal(db: AsyncSession, session: dict[str, Any], scenario: dict[str, Any], action: dict[str, Any],
                        parsed: dict[str, Any], participants: list[str]) -> dict[str, Any]:
    """Перевязка: ½ ответа и больше останавливает кровь, полный ответ закрывает рану (хп она не возвращает).
    Без перевязки (бинт, травы, огонь для прижигания) проверка идёт с помехой."""
    sid, hero_id = session["id"], action["hero_id"]
    target_id = parsed.get("target_hero") or hero_id
    hs = await world.hero_row(db, sid, hero_id)
    target = await world.hero_row(db, sid, target_id)
    if not target or target["zone_id"] != hs["zone_id"]:
        return {"hero_id": hero_id, "no_roll": True, "participants": participants, "text": "Раненого рядом нет."}
    injuries = await world.wounds(db, sid, target_id)
    if not injuries:
        return {"hero_id": hero_id, "no_roll": True, "participants": participants, "text": "Перевязывать нечего."}
    kit = actions.has_heal_kit(hs["inventory"])
    stat_key = parsed.get("required_stat", "wits")
    roll, _ = await _checked_roll(
        db, session, scenario, hero_id, hs,
        {**parsed, "disadvantage": bool(parsed.get("disadvantage")) or not kit,
         "edge_reason": parsed.get("edge_reason") or (None if kit else "нет перевязки")},
        "craft", stat_key, alone=False, partner=False, label=f"Лечение · {actions.STAT_LABELS[stat_key]}")
    wound = max(injuries, key=lambda w: (w["bleeding"], w["severity"] == "heavy", w["id"]))   # сначала то, что кровоточит
    result = rules.bandage_result(roll.share)
    effects: list[str] = []
    if result == "healed":
        await db.execute(text("DELETE FROM injury WHERE id = :i"), {"i": wound["id"]})
        effects.append(f"wound healed: {wound['body_part']}")
    elif result == "stopped" and wound["bleeding"]:
        await db.execute(text("UPDATE injury SET bleeding = 0 WHERE id = :i"), {"i": wound["id"]})
        effects.append(f"bleeding stopped: {wound['body_part']}")
    return _result(hero_id, parsed.get("intent", ""), roll.outcome.value, effects=effects, natural=roll.natural,
                   participants=participants, target_hero=target_id, share=roll.share)


# ------------------------------------------------------------------- воскрешение
async def _resolve_resurrect(db: AsyncSession, session: dict[str, Any], scenario: dict[str, Any], action: dict[str, Any],
                             parsed: dict[str, Any], participants: list[str]) -> dict[str, Any]:
    """Воскресить павшего: результат ¾ и выше. Он встаёт с 20 хп, воскрешающий получает 10 урона; на провале цены нет."""
    sid, hero_id = session["id"], action["hero_id"]
    target_id = parsed.get("target_hero")
    hs = await world.hero_row(db, sid, hero_id)
    target = await world.hero_row(db, sid, target_id) if target_id else None
    if not target or not rules.is_dead(target["hp"]) or target["zone_id"] != hs["zone_id"]:
        return {"hero_id": hero_id, "no_roll": True, "participants": participants, "text": "Воскрешать некого."}
    if not rules.can_resurrect(hs["hp"]):
        return {"hero_id": hero_id, "no_roll": True, "participants": participants,
                "text": "Сил не хватит: воскрешение стоит 10 хп."}
    roll, _ = await _checked_roll(db, session, scenario, hero_id, hs, parsed, "ritual", "spirit", alone=False,
                                  partner=False, label="Воскрешение · Дух")
    effects: list[str] = []
    if rules.resurrection_succeeds(roll.share):
        await db.execute(text("UPDATE hero_state SET hp = :hp WHERE session_id = :s AND hero_id = :h"),
                         {"hp": rules.RESURRECT_HP, "s": sid, "h": target_id})
        await db.execute(text("UPDATE player_binding SET turn_status = 'idle' WHERE session_id = :s AND hero_id = :h "
                              "AND turn_status = 'downed'"), {"s": sid, "h": target_id})
        await lose_hp(db, sid, hero_id, rules.RESURRECT_COST)
        effects += ["hero resurrected", f"resurrector hit: -{rules.RESURRECT_COST}"]
    else:
        effects.append("resurrection failed")
    return _result(hero_id, parsed.get("intent", ""), roll.outcome.value, effects=effects, natural=roll.natural,
                   participants=participants, target_hero=target_id, share=roll.share)


# ------------------------------------------------------------- такт мира и триггеры
async def _was_triggered(db: AsyncSession, sid: str, key: str) -> bool:
    return bool(await world.row(db, "SELECT id FROM story_event WHERE session_id = :s AND type = 'trigger' "
                                    "AND payload_json = :p", s=sid, p=json.dumps({"key": key})))


async def _mark_triggered(db: AsyncSession, sid: str, key: str, round_no: int) -> None:
    await db.execute(text("INSERT INTO story_event (session_id, round_no, type, payload_json) VALUES (:s, :r, 'trigger', :p)"),
                     {"s": sid, "r": round_no, "p": json.dumps({"key": key})})


async def end_of_turn_world(db: AsyncSession, sid: str, scenario: dict[str, Any]) -> None:
    """Конец хода после исходов и защиты: номер хода растёт, часы угроз тикают на одно деление (решение заказчика),
    запускаются кат-сцены по часам, заданиям и победе над врагами."""
    from app.services.rounds import play_cutscene
    await db.execute(text("UPDATE game_session SET round_no = round_no + 1 WHERE id = :s"), {"s": sid})
    session = await _fresh(db, sid)
    round_no = session["round_no"]
    active_locs = await world.active_locations(db, sid)
    clocks = [{"id": c["id"], "location": c["location_id"], "filled": c["filled"], "segments": c["segments"],
               "resolved": bool(c["resolved"])} for c in await world.clock_rows(db, sid)]
    ticked, _ = rules.tick_clocks(clocks, active_locs)
    for c in ticked:
        await db.execute(text("UPDATE clock SET filled = :f WHERE session_id = :s AND id = :c"),
                         {"f": c["filled"], "s": sid, "c": c["id"]})
    clocks_after = {c["id"]: c["filled"] for c in await world.clock_rows(db, sid)}
    for sc in scenario["clocks"]:
        before, after = 0, clocks_after[sc["id"]]          # повтор исключает отметка _was_triggered
        for milestone, cs_id in (sc.get("cutscene_at") or {}).items():
            key = f"clock:{sc['id']}:{milestone}"
            if before < milestone <= after and not await _was_triggered(db, sid, key):
                await _mark_triggered(db, sid, key, round_no)
                await play_cutscene(db, sid, cs_id, round_no)
        if before < sc["segments"] == after:
            key = f"clock:{sc['id']}:full"
            if not await _was_triggered(db, sid, key):
                await _mark_triggered(db, sid, key, round_no)
                if sc.get("cutscene_on_full"):
                    await play_cutscene(db, sid, sc["cutscene_on_full"], round_no)
                elif sc.get("on_full_text"):
                    await publish(db, sid, "all", "narration.public", {"kind": "public", "round": round_no,
                                                                       "text": sc["on_full_text"]})
    levels = await world.task_public_levels(db, sid)
    for cs in scenario.get("cutscenes", []):
        if cs["trigger"] == "task_level" and levels.get(cs["task"], 0) >= cs["level"]:
            key = f"task:{cs['task']}:{cs['level']}"
            if not await _was_triggered(db, sid, key):
                await _mark_triggered(db, sid, key, round_no)
                await play_cutscene(db, sid, cs["id"], round_no)
        if cs["trigger"] == "combat_defeat":
            hostile = [n for n in await world.npc_rows(db, sid) if n["attitude"] == "hostile" and n["state"].get("kind") != "npc"]
            if hostile and all(n["state"].get("state") == "defeated" for n in hostile):
                key = "combat:all_defeated"
                if not await _was_triggered(db, sid, key):
                    await _mark_triggered(db, sid, key, round_no)
                    await play_cutscene(db, sid, cs["id"], round_no)


# ------------------------------------------------------------------ сжатый слепок мира
async def world_snapshot(db: AsyncSession, session: dict[str, Any]) -> str:
    """Короткая сводка для диктора (до ~150 токенов): только публичное, без скрытой правды."""
    sid = session["id"]
    scenario = world.scenario_of(session)
    heroes = content.heroes_catalog()
    parts = []
    for h in (await world.all_hero_rows(db, sid))[:6]:
        zone = scenario["zone_names"].get(h["zone_id"], h["zone_id"])
        parts.append(f"{heroes[h['hero_id']]['name'].split()[0]}@{zone}")
    clocks = ",".join(f"{c['id']}:{c['filled']}/{c['segments']}" for c in (await world.clock_rows(db, sid))[:4])
    foes = ",".join(f"{n['name']}:{combat_rules.condition_of(n['state']['hp'], n['state']['hp_max'])}" for n in await world.npc_rows(db, sid)
                    if n["attitude"] == "hostile" and n["state"].get("state") == "engaged")[:80]
    return f"герои:{';'.join(parts)}|угрозы:{clocks}|враги:{foes or '-'}"[:420]


async def recent_lines(db: AsyncSession, sid: str, limit: int = 3) -> list[str]:
    rows = await world.rows(db, "SELECT public_text FROM story_event WHERE session_id = :s AND type = 'narration' "
                                "ORDER BY id DESC LIMIT :n", s=sid, n=limit)
    return [r["public_text"] for r in reversed(rows) if r["public_text"]]


# ------------------------------------------------------------------ бросок игрока
RESOLVERS = {"investigate": _resolve_investigate, "free_improvisation": _resolve_free, "combat": _resolve_combat,
             "interrogate": _resolve_interrogation, "heal": _resolve_heal, "resurrect": _resolve_resurrect,
             "use_item": _resolve_use_item}


async def _engine_result(db: AsyncSession, session: dict[str, Any], scenario: dict[str, Any],
                         res: dict[str, Any]) -> dict[str, Any]:
    heroes = content.heroes_catalog()
    return {
        "hero_profile": {"id": res["hero_id"], "name": heroes[res["hero_id"]]["name"], "title": heroes[res["hero_id"]]["title"]},
        "action": res["intent"], "intent": res["intent"], "outcome": res["outcome"], "share": res.get("share"),
        "effects": res["effects"],
        "revealed": res["revealed"], "clocks_changed": res["clocks_changed"],
        "clock_phrases": _clock_phrases(scenario, res["clocks_changed"]),
        "scene_facts": scenario.get("scene_facts", []), "enemy_facts": {},
        "cruelty": world.settings_of(session).get("cruelty", "restrained"),
        "world": await world_snapshot(db, session), "recent": await recent_lines(db, session["id"]),
    }
