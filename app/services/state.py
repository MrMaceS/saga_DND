"""Построение состояний для Стола и для руки каждого игрока. Клиент получает только то, что знает его герой."""
import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.repositories import SessionRepository
from app.engine import abilities, content, map_state
from app.engine import combat as combat_rules
from app.services import death, world
from engine import rules

FEED_TYPES = ("narration.public", "feed.message")
SIMPLE_CHIPS = ["Осмотреться", "Прислушаться", "Подождать"]
def phase_label(phase: str, status: str, defending: set[str], hero_id: str) -> str:
    """Что делает игрок в текущей фазе хода (для Стола): думает, написал, бросает, защищается, готов."""
    if status in ("away", "ai", "downed", "unconscious"):
        return TURN_LABELS.get(status, status)
    if phase == "defending":
        return "защищается" if hero_id in defending else "готов"
    if phase == "rolling":
        return "бросает кубик" if status == "awaiting_confirmation" else "бросил"
    if status == "action_chosen":
        return "написал действие"
    if status == "turn_ended":
        return "пропускает ход"
    return TURN_LABELS.get(status, status)


TURN_LABELS = {"idle": "думает", "thinking": "думает", "action_chosen": "действие выбрано",
               "awaiting_confirmation": "бросает кубик", "in_group_action": "помогает соратнику",
               "turn_ended": "готов", "downed": "погиб", "unconscious": "без сознания",
               "away": "нет связи", "ai": "ушёл, ведёт диктор"}


# ---------------------------------------------------------------- Free-Flow: враг и музыка
def _clock_threat(clock: dict[str, Any]) -> int:
    segments = max(1, int(clock["segments"]))
    return min(100, round(int(clock["filled"]) / segments * 100))


async def _latest_enemy_state(db: AsyncSession, session_id: str) -> dict[str, Any] | None:
    """Публичный враг боя: только тот, с кем уже вступили в схватку (иначе стол выдал бы скрытых врагов)."""
    for npc in await world.npc_rows(db, session_id):
        st = npc["state"]
        if npc["attitude"] == "hostile" and st.get("state") == "engaged":
            return {"id": npc["id"], "name": npc["name"], "kind": st.get("kind"), "status": st.get("state"),
                    "condition": combat_rules.condition_of(st["hp"], st["hp_max"]) if "hp" in st else None,
                    "hp_pct": combat_rules.hp_percent(st["hp"], st["hp_max"]) if "hp" in st else None}
    return None


def _music_state(session: dict[str, Any], threat: int, enemy: dict[str, Any] | None) -> dict[str, Any]:
    scenario = world.scenario_of(session)
    zone_text = " ".join(str(v).lower() for v in list(scenario.get("zone_names", {}).values())[:30])
    night = scenario.get("time") == "night" or "причал" in zone_text or "пирс" in zone_text
    ambience = "night_pier" if night else "longhouse_fire"
    return {
        "mode": "battle" if enemy or threat >= 60 else "calm",
        "threat": threat,
        "ambience": ambience,
        "calm": "/assets/audio/music/calm_hladmark.ogg",
        "battle": "/assets/audio/music/battle_drums.ogg",
        "ambience_url": f"/assets/audio/ambience/{ambience}.ogg",
        "volume": 0.22,
    }


def reader_hero(session: dict[str, Any], players: list[dict[str, Any]]) -> str | None:
    mode = world.settings_of(session).get("reader_mode", "off")
    with_heroes = [p for p in players if p["hero_id"]]
    if mode == "rotate" and with_heroes:
        return with_heroes[(session["scene_no"] - 1) % len(with_heroes)]["hero_id"]
    if mode == "volunteers":
        return next((p["hero_id"] for p in with_heroes if p["is_reader"]), None)
    return None


async def feed_for(db: AsyncSession, sid: str, audiences: tuple[str, ...], limit: int = 40) -> list[dict[str, Any]]:
    placeholders = ",".join(f":a{i}" for i in range(len(audiences)))
    params = {f"a{i}": a for i, a in enumerate(audiences)}
    found = await world.rows(
        db, f"SELECT id, audience, type, payload_json FROM ws_event WHERE session_id = :s "
            f"AND type IN ('narration.public','feed.message') AND audience IN ({placeholders}) "
            f"ORDER BY id DESC LIMIT :n", s=sid, n=limit, **params)
    items = []
    for r in reversed(found):
        payload = json.loads(r["payload_json"])
        payload["seq"] = r["id"]
        items.append(payload)
    return items


def lobby_block(session: dict[str, Any], players: list[dict[str, Any]]) -> dict[str, Any]:
    heroes = content.heroes_catalog()
    return {
        "players": [{"player_name": p["player_name"], "hero_id": p["hero_id"],
                     "hero_name": heroes[p["hero_id"]]["name"] if p["hero_id"] else None,
                     "ready": bool(p["ready"]), "sworn_oath": bool(p["sworn_oath"]),
                     "connected": False} for p in players],
        "taken_heroes": {p["hero_id"]: p["player_name"] for p in players if p["hero_id"]},
        "player_count": session["player_count"],
    }


async def open_votes(db: AsyncSession, sid: str) -> list[dict[str, Any]]:
    out = []
    for v in await world.rows(db, "SELECT * FROM setting_vote WHERE session_id = :s AND status = 'open' ORDER BY id", s=sid):
        out.append({"id": v["id"], "key": v["key"], "value": v["value"], "proposer": v["proposer"],
                    "votes": json.loads(v["votes_json"]), "rule": rules.SETTING_VOTE_RULE.get(
                        {"reader_mode": "reader"}.get(v["key"], v["key"]), "majority")})
    return out


async def _hero_positions(db: AsyncSession, sid: str) -> dict[str, dict[str, Any]]:
    return {h["hero_id"]: h for h in await world.all_hero_rows(db, sid)}


async def build_table_map_payload(db: AsyncSession, session: dict[str, Any]) -> dict[str, Any]:
    scenario = world.scenario_of(session)
    sid = session["id"]
    heroes = await _hero_positions(db, sid)
    return map_state.build_table_map(
        scenario, await world.visited_zones_global(db, sid), await world.clock_rows(db, sid),
        await world.active_locations(db, sid), await _task_levels_public(db, sid, scenario),
        {h: r["zone_id"] for h, r in heroes.items()})


async def _task_levels_public(db: AsyncSession, sid: str, scenario: dict[str, Any]) -> dict[str, int]:
    return await world.task_public_levels(db, sid)


async def build_table_state(db: AsyncSession, session: dict[str, Any], connected_heroes: set[str] | None = None) -> dict[str, Any]:
    from app.services import turns           # turns тянет sync, а sync этот модуль: импорт позже
    sid = session["id"]
    repo = SessionRepository(db)
    players = await repo.players(sid)
    heroes_cat = content.heroes_catalog()
    story = content.story_by_id(session["story_id"]) or {}
    defending = {r["hero_id"] for r in await turns.pending_defenses(db, sid)}
    state: dict[str, Any] = {
        "session": {"code": session["join_code"], "name": session["name"], "status": session["status"],
                    "round_no": session["round_no"], "phase": session["round_phase"],
                    "story_id": session["story_id"], "story_title": story.get("title", session["story_id"]),
                    "player_count": session["player_count"], "settings": world.settings_of(session)},
        "turn": {"no": session["round_no"], "phase": session["round_phase"],
                 "waiting_for": await turns.waiting_for(db, session) if session["status"] == "playing" else []},
        "lobby": lobby_block(session, players),
        "votes": await open_votes(db, sid),
        "reader": reader_hero(session, players),
        "feed": await feed_for(db, sid, ("table", "all")),
    }
    enemy = await _latest_enemy_state(db, sid)
    threat = max([_clock_threat(c) for c in await world.clock_rows(db, sid)] or [0])
    state["combat"] = {"enemy": enemy, "active": bool(enemy)}
    state["music"] = _music_state(session, threat, enemy)
    for p in state["lobby"]["players"]:
        p["connected"] = bool(connected_heroes and p["hero_id"] in connected_heroes)
    if session["status"] in ("playing", "paused", "finished"):
        scenario = world.scenario_of(session)
        hero_rows = {h["hero_id"]: h for h in await world.all_hero_rows(db, sid)}
        visited = await world.visited_zones_global(db, sid)
        state["map"] = await build_table_map_payload(db, session)
        state["players"] = []
        tiles: dict[str, list[str]] = {}
        for p in players:
            if not p["hero_id"]:
                continue
            h = hero_rows.get(p["hero_id"])
            zone = h["zone_id"] if h else None
            status = p["status"] if p["status"] in ("away", "ai") else p["turn_status"]
            state["players"].append({
                "hero_id": p["hero_id"], "hero_name": heroes_cat[p["hero_id"]]["name"],
                "title": heroes_cat[p["hero_id"]]["title"], "player_name": p["player_name"],
                "turn_status": p["turn_status"],
                "turn_label": phase_label(session["round_phase"], status, defending, p["hero_id"]),
                "away": p["status"] != "active", "left": p["status"] == "ai", "zone_id": zone if zone in visited else None,
                "location_id": h["location_id"] if h else None,
                "hp": h["hp"] if h else None, "hp_max": rules.HERO_HP, "dead": bool(h) and rules.is_dead(h["hp"])})
            if h:
                tiles.setdefault(h["location_id"], []).append(p["hero_id"])
        state["tiles"] = [{"location_id": loc, "name": scenario["locations"][loc]["name"], "hero_ids": ids}
                          for loc, ids in tiles.items()]
        state["split"] = len(tiles) > 1
        state["location_limit_reached"] = len(tiles) >= rules.MAX_OCCUPIED_LOCATIONS
        state["roll_feed"] = await roll_feed(db, sid)
        state["gods_voice"] = [e["text"] for e in await death.recent(db, sid, "death", 3)]      # «Голос богов»
        state["spirit_lines"] = await death.recent(db, sid, "spirit", 6)
        state["scene_lost"] = await death.scene_is_lost(db, sid)
    return state


OUTCOME_TEXT = {"critical_fail": "провал", "fail": "провал", "quarter": "¼ ответа", "half": "½ ответа",
                "three_quarters": "¾ ответа", "full": "полный ответ"}


def split_inventory(hero: dict[str, Any], hs: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Рюкзак из двух частей (раздел 10): снаряжение (стартовые вещи героя, оружие с числом атаки) и находки
    (найденное и придуманное ИИ). Лимита слотов нет."""
    start = {i.lower() for i in hero["start_items"]}
    gear, finds = [], []
    for name in hs["inventory"]:
        meta = hs.get("ai_items", {}).get(name.lower())
        item: dict[str, Any] = {"name": name}
        if hero.get("weapon") and name.lower() == hero["weapon"].lower():
            item["attack"] = hero["attack"]
        if meta:
            item.update(kind=meta["kind"], attack=meta["attack"], heal_hp=meta["heal_hp"], side_effect=meta["side_effect"])
        if rules.armor_kind(name):
            item["armor"] = rules.armor_kind(name)
        (gear if name.lower() in start and not meta else finds).append({k: v for k, v in item.items() if v is not None})
    return gear, finds


async def roll_feed(db: AsyncSession, sid: str, limit: int = 8) -> list[dict[str, Any]]:
    """Лента бросков Стола: «Рагнар: 14, ¾ ответа». Последние броски партии, новые в конце."""
    heroes = content.heroes_catalog()
    rows = await world.rows(
        db, "SELECT id, hero_id, kind, natural, natural2, modifier, mode, outcome, round_no FROM dice_roll "
            "WHERE session_id = :s AND kind IN ('check', 'attack', 'defense', 'shout') ORDER BY id DESC LIMIT :n",
        s=sid, n=limit)
    out = []
    for r in reversed(rows):
        name = heroes[r["hero_id"]]["name"].split()[0]
        total = r["natural"] + r["modifier"]
        word = OUTCOME_TEXT.get(r["outcome"], r["outcome"])
        out.append({"id": r["id"], "hero_id": r["hero_id"], "hero_name": name, "kind": r["kind"], "total": total,
                    "outcome": r["outcome"], "mode": r["mode"], "dice": [d for d in (r["natural"], r["natural2"]) if d],
                    "text": f"{name}: {'защита ' if r['kind'] == 'defense' else ''}{total}, {word}"})
    return out


def _hero_card(hero: dict[str, Any], hs: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "id": hero["id"], "name": hero["name"], "title": hero["title"], "stats": (hs or hero)["stats"],
        "hp": hs["hp"] if hs else hero["hp"], "hp_max": rules.HERO_HP,
        "weapon": hero.get("weapon"), "attack": hero["attack"], "gift": hero["gift"], "weakness": hero["weakness"],
        "action_ability": hero["action_ability"], "minor_ability": hero["minor_ability"],
        "goal": {**hero["goal"], "progress": hs["goal_progress"] if hs else 0},
        "interrogation": hero["interrogation"],
    }


async def build_hand_state(db: AsyncSession, session: dict[str, Any], player: dict[str, Any]) -> dict[str, Any]:
    from app.services import turns
    sid = session["id"]
    repo = SessionRepository(db)
    players = await repo.players(sid)
    heroes_cat = content.heroes_catalog()
    state: dict[str, Any] = {
        "session": {"code": session["join_code"], "name": session["name"], "status": session["status"],
                    "round_no": session["round_no"], "phase": session["round_phase"],
                    "story_title": (content.story_by_id(session["story_id"]) or {}).get("title"),
                    "settings": world.settings_of(session)},
        "me": {"player_name": player["player_name"], "hero_id": player["hero_id"], "ready": bool(player["ready"]),
               "sworn_oath": bool(player["sworn_oath"]), "turn_status": player["turn_status"]},
        "lobby": lobby_block(session, players),
        "votes": await open_votes(db, sid),
        "reader": {"hero_id": reader_hero(session, players)},
    }
    state["reader"]["is_me"] = bool(player["hero_id"]) and state["reader"]["hero_id"] == player["hero_id"]
    if not player["hero_id"] or session["status"] not in ("playing", "paused", "finished"):
        if player["hero_id"]:
            state["hero"] = _hero_card(heroes_cat[player["hero_id"]], None)
        return state

    hero_id = player["hero_id"]
    scenario = world.scenario_of(session)
    hero = heroes_cat[hero_id]
    hs = await world.hero_row(db, sid, hero_id)
    wound_rows = await world.wounds(db, sid, hero_id)
    wound_objs = world.wound_objects(wound_rows)
    visited = await world.visited_zones_hero(db, sid, hero_id)
    zone_id = hs["zone_id"]
    all_heroes = await world.all_hero_rows(db, sid)
    here = [h["hero_id"] for h in all_heroes if h["zone_id"] == zone_id and h["hero_id"] != hero_id]

    card = _hero_card(hero, hs)
    card.update({
        "hp": hs["hp"], "hp_max": rules.HERO_HP, "weapon": hero.get("weapon"),
        "attack": rules.hero_attack(hero.get("weapon"), hero["attack"], hs["inventory"], world.found_attacks(hs)),
        "minor_ready": "minor_ability" not in abilities.normalized(hs["abilities"])["used"],
        "ability_status": {k: abilities.activation_error(hero, hs["abilities"], k, hs["hp"])
                           for k in abilities.SLOTS if abilities.is_activatable(hero, k)},
        "inventory": [i for i in hs["inventory"]],
        "gear": split_inventory(hero, hs)[0], "finds": split_inventory(hero, hs)[1],
        "wounds": [{"body_part": w["body_part"], "side": w["side"], "severity": w["severity"],
                    "bleeding": bool(w["bleeding"])} for w in wound_rows],
        "bleeding": rules.bleeding_loss(wound_objs),
        "downed": hs["hp"] <= 0, "dead": hs["hp"] <= 0,
        "secrets": {"story": {"state": hs["secrets"]["story"],
                              "text": hero["secrets"]["story"] if hs["secrets"]["story"] == "known" else None},
                    "personal": {"state": hs["secrets"]["personal"],
                                 "text": hero["secrets"]["personal"] if hs["secrets"]["personal"] == "known" else None}},
    })
    state["hero"] = card

    facts = await world.facts_of_hero(db, sid, hero_id)
    levels = await world.hero_task_levels(db, sid, hero_id)
    known_tasks = []
    for t in scenario["tasks"]:
        lvl = levels.get(t["id"], 0)
        if lvl >= 1:
            known_tasks.append({"id": t["id"], "level": lvl, "text": t["levels"][lvl],
                                "title": t["title"] if lvl >= 2 else None, "zone": t["zone"] if lvl >= 2 else None})
    state["tasks"] = known_tasks
    state["facts"] = [f for f in facts if not f["id"].startswith("task:")]
    state["clues"] = [f for f in facts if f["id"].startswith("clue:")]

    chip_tasks = [{"id": t["id"], "level": levels.get(t["id"], 0), "known_by": [hero_id],
                   "phrases": {int(k): v for k, v in t.get("chip_phrases", {}).items()}, "updated_round": 0}
                  for t in scenario["tasks"]]
    state["chips"] = rules.build_chips(chip_tasks, hero_id, SIMPLE_CHIPS, rotation=session["round_no"])

    zone_level = max([levels.get(t["id"], 0) for t in scenario["tasks"] if t["zone"] == zone_id] or [0])
    view_levels = {int(k): v for k, v in scenario.get("views", {}).get(zone_id, {}).items()}
    best = max([k for k in view_levels if k <= zone_level] or [0])
    image = view_levels.get(best)
    state["view"] = {"zone_id": zone_id, "zone_name": scenario["zone_names"][zone_id], "level": zone_level,
                     "image": image, "image_url": content.small_image_url(image)}

    task_zones = {t["zone"] for t in scenario["tasks"] if levels.get(t["id"], 0) >= 1}
    state["map"] = map_state.build_personal_map(scenario, hero_id, visited, zone_id, here, task_zones)
    state["heard_by"] = [{"hero_id": h, "name": heroes_cat[h]["name"]} for h in here]
    state["feed"] = await feed_for(db, sid, ("all", f"hero:{hero_id}"))
    state["terrain"] = [t for t in scenario.get("terrain", []) if t["zone"] == zone_id]
    pending = await world.row(
        db, "SELECT id, raw_text, parsed_json, status FROM action WHERE session_id = :s AND hero_id = :h "
            "AND status IN ('draft','confirmed') ORDER BY id DESC LIMIT 1", s=sid, h=hero_id)
    pending_card = json.loads(pending["parsed_json"] or "{}").get("card") if pending else None
    state["pending_action"] = ({"id": pending["id"], "status": pending["status"], "raw_text": pending["raw_text"],
                                "card": pending_card} if pending else None)
    awaiting = bool(pending) and pending["status"] == "confirmed" and player["turn_status"] == "awaiting_confirmation"
    state["pending_roll"] = ({"action_id": pending["id"], "label": (pending_card or {}).get("label", "Проверка"),
                              "stat": (pending_card or {}).get("stat", ""), "dc": (pending_card or {}).get("difficulty"), "mode": (pending_card or {}).get("mode"),
                              "button": "БРОСИТЬ 1d20"} if awaiting else None)
    state["can_act"] = rules.can_act(player["turn_status"]) and session["round_phase"] == "declaring"
    state["turn"] = {"no": session["round_no"], "phase": session["round_phase"],
                     "declared": player["turn_status"] in turns.DECLARED,
                     "waiting_for": await turns.waiting_for(db, session) if session["status"] == "playing" else []}
    mine = await turns.pending_defenses(db, sid, hero_id)
    if mine:
        foe = await world.npc_row(db, sid, mine[0]["enemy_id"])
        state["pending_defense"] = {"enemy": foe["name"] if foe else "Враг", "button": "ЗАЩИТА 1d20",
                                    "count": len(mine)}
    else:
        state["pending_defense"] = None
    enemy = await _latest_enemy_state(db, sid)
    state["combat"] = {"enemy": enemy, "active": bool(enemy)}
    state["consent_requests"] = await consent_requests_for(db, session, hero_id)
    state["moved_pending"] = hs.get("pending_zone")
    state["gods_voice"] = [e["text"] for e in await death.recent(db, sid, "death", 3)]
    state["spirit_lines"] = await death.recent(db, sid, "spirit", 6)
    mine = [e for e in state["spirit_lines"] if e.get("hero_id") == hero_id and e["round"] == session["round_no"]]
    state["spirit"] = {"limit": rules.SPIRIT_MAX_CHARS, "is_dead": rules.is_dead(hs["hp"]),
                       "can_whisper": rules.is_dead(hs["hp"]) and not mine}
    state["scene_lost"] = await death.scene_is_lost(db, sid)
    return state


async def consent_requests_for(db: AsyncSession, session: dict[str, Any], hero_id: str) -> list[dict[str, Any]]:
    out = []
    heroes_cat = content.heroes_catalog()
    for a in await world.rows(db, "SELECT id, hero_id, parsed_json FROM action WHERE session_id = :s "
                                  "AND status = 'confirmed'", s=session["id"]):
        parsed = json.loads(a["parsed_json"] or "{}")
        consents = parsed.get("consents", {})
        if consents.get(hero_id) == "pending":
            out.append({"action_id": a["id"], "from_hero": a["hero_id"],
                        "from_name": heroes_cat[a["hero_id"]]["name"], "intent": parsed.get("intent", "")})
    return out
