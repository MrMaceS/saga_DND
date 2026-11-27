"""Общие ходы (раздел 2): все пишут заявки, затем все бросают кубики, сервер разрешает исходы, враги бьют,
каждый атакованный защищается. Ход идёт дальше, когда ответили все, кого ждут (живые и на связи).
Хост может пропустить молчащего: герой осторожно держится без броска, защиту за него бросает сервер без бонусов.

Фазы (game_session.round_phase): declaring -> rolling -> defending -> declaring (следующий ход)."""
import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.repositories import SessionRepository
from app.domain.errors import SagaError
from app.engine import abilities, combat as combat_rules, content, dice_provider
from app.services import ability_use, resolve, turn_ai, world
from app.services.savegame import autosave
from app.services.sync import atomic, hero_busy, publish, push_states, session_lock
from app.ws.hub import hub
from engine import rules

logger = logging.getLogger(__name__)

DECLARED = {"action_chosen", "turn_ended", "awaiting_confirmation", "in_group_action"}
GONE = ("downed", "unconscious")


async def _fresh(db: AsyncSession, sid: str) -> dict[str, Any]:
    return await world.row(db, "SELECT * FROM game_session WHERE id = :s", s=sid)


async def awaited(db: AsyncSession, sid: str) -> list[dict[str, Any]]:
    """Кого ждёт ход: живые игроки на связи (ушедшие, ведомые диктором и павшие ход не задерживают)."""
    return await world.rows(
        db, "SELECT hero_id, turn_status FROM player_binding WHERE session_id = :s AND hero_id IS NOT NULL "
            "AND status = 'active' AND turn_status NOT IN ('downed', 'unconscious') ORDER BY rowid", s=sid)


async def pending_defenses(db: AsyncSession, sid: str, hero_id: str | None = None) -> list[dict[str, Any]]:
    q = "SELECT * FROM turn_defense WHERE session_id = :s AND status = 'pending'"
    args: dict[str, Any] = {"s": sid}
    if hero_id:
        q += " AND hero_id = :h"
        args["h"] = hero_id
    return await world.rows(db, q + " ORDER BY id", **args)


async def waiting_for(db: AsyncSession, session: dict[str, Any]) -> list[str]:
    """Имена героев, чьего ответа ждёт текущая фаза (для Стола и Руки)."""
    sid, phase = session["id"], session["round_phase"]
    heroes = content.heroes_catalog()
    if phase == "defending":
        ids = list(dict.fromkeys(r["hero_id"] for r in await pending_defenses(db, sid)))
    elif phase == "rolling":
        ids = [p["hero_id"] for p in await awaited(db, sid) if p["turn_status"] == "awaiting_confirmation"]
    else:
        ids = [p["hero_id"] for p in await awaited(db, sid) if p["turn_status"] not in DECLARED]
    return [heroes[h]["name"].split()[0] for h in ids]


# ---------------------------------------------------------------------------------------------- автомат
async def advance(db: AsyncSession, sid: str) -> None:
    """Двигает ход, пока есть что двигать. Вызывается после каждого события: заявка, бросок, защита, пропуск, уход."""
    for _ in range(8):
        session = await _fresh(db, sid)
        if not session or session["status"] != "playing":
            return
        phase = session["round_phase"]
        if phase == "declaring":
            players = await awaited(db, sid)
            if not players or any(p["turn_status"] not in DECLARED for p in players):
                return
            if turn_ai.parse_enabled(sid) and await _has_confirmed_actions(db, sid):
                async with atomic(db):                       # запрос ИИ №1: один разбор на все заявки хода
                    await db.execute(text("UPDATE game_session SET round_phase = 'parsing' WHERE id = :s"), {"s": sid})
                    await publish(db, sid, "all", "turn.phase", {"phase": "parsing", "round": session["round_no"]})
                turn_ai.PARSING.add(sid)
                hub.spawn(turn_ai.run_parse(sid))
                return
            async with atomic(db):
                await _begin_rolling(db, session)
        elif phase == "parsing":
            return                                          # ждём ответа ИИ (или его отказа)
        elif phase == "rolling":
            if any(p["turn_status"] == "awaiting_confirmation" for p in await awaited(db, sid)):
                return
            async with atomic(db):
                await _resolve_turn(db, session)
            hub.spawn(turn_ai.narrate_turn(sid, session["round_no"]))          # запрос ИИ №2 после записи исходов
        elif phase == "defending":
            await _auto_defend_absent(db, session)
            if await pending_defenses(db, sid):
                return
            async with atomic(db):
                await _finish_turn(db, session)
        else:
            return


async def _has_confirmed_actions(db: AsyncSession, sid: str) -> bool:
    row = await world.row(db, "SELECT COUNT(*) AS n FROM action WHERE session_id = :s AND status = 'confirmed'", s=sid)
    return row["n"] > 0


async def recover(db: AsyncSession, sid: str) -> None:
    """Сервер перезапускали посреди разбора заявок: фаза не должна зависнуть, ход идёт к броскам с локальным разбором."""
    session = await _fresh(db, sid)
    if session and session["round_phase"] == "parsing" and sid not in turn_ai.PARSING:
        async with atomic(db):
            await _begin_rolling(db, session)
        await advance(db, sid)


async def _begin_rolling(db: AsyncSession, session: dict[str, Any]) -> None:
    sid = session["id"]
    await db.execute(text("UPDATE game_session SET round_phase = 'rolling' WHERE id = :s"), {"s": sid})
    present = {p["hero_id"] for p in await awaited(db, sid)}
    for a in await world.rows(db, "SELECT id, hero_id FROM action WHERE session_id = :s AND status = 'confirmed'", s=sid):
        if a["hero_id"] not in present:                       # ушёл или ведётся диктором: заявка отпадает
            await db.execute(text("UPDATE action SET status = 'rejected' WHERE id = :i"), {"i": a["id"]})
            continue
        parsed = json.loads((await world.row(db, "SELECT parsed_json FROM action WHERE id = :i", i=a["id"]))["parsed_json"])
        status = "turn_ended" if parsed.get("auto_success") else "awaiting_confirmation"    # пустяк удаётся без броска
        await db.execute(text("UPDATE player_binding SET turn_status = :st WHERE session_id = :s AND hero_id = :h"),
                         {"st": status, "s": sid, "h": a["hero_id"]})
    await db.execute(text("UPDATE player_binding SET turn_status = 'turn_ended' WHERE session_id = :s "
                          "AND turn_status IN ('action_chosen', 'in_group_action')"), {"s": sid})
    await publish(db, sid, "all", "turn.phase", {"phase": "rolling", "round": session["round_no"]})


# ------------------------------------------------------------------------------------- бросок кубиков
async def press_roll(sid: str, token: str, action_id: int) -> None:
    """Кнопка «БРОСИТЬ 1d20»: кубики брошены и сохранены (второй при преимуществе или помехе бросает сервер);
    исход считается, когда бросят все."""
    from app.db.engine import async_session
    async with async_session() as probe:
        me = await SessionRepository(probe).player_by_token(sid, token)
    if not me or not me["hero_id"]:
        raise SagaError("forbidden", "У вас нет героя")
    hero_id = me["hero_id"]
    with hero_busy(sid, hero_id):
        async with session_lock(sid):
            async with async_session() as db:
                session = await _fresh(db, sid)
                player = await SessionRepository(db).player_by_token(sid, token)
                if session["status"] != "playing":
                    raise SagaError("invalid_state", "Сага ещё не началась")
                action = await world.row(db, "SELECT * FROM action WHERE id = :i AND session_id = :s AND hero_id = :h",
                                         i=action_id, s=sid, h=hero_id)
                if session["round_phase"] != "rolling" or not action or action["status"] != "confirmed" \
                        or player["turn_status"] != "awaiting_confirmation":
                    raise SagaError("not_found", "Сейчас нечего бросать")
                parsed = json.loads(action["parsed_json"])
                if any(v == "pending" for v in parsed.get("consents", {}).values()):
                    raise SagaError("action_unavailable", "Ждём ответа соратника")
                mode = parsed["card"].get("mode")
                async with atomic(db):
                    dice = list(dice_provider.base_roller().roll_scale(0, mode).dice)
                    parsed["preroll"] = dice
                    await db.execute(text("UPDATE action SET parsed_json = :p WHERE id = :i"),
                                     {"p": json.dumps(parsed, ensure_ascii=False), "i": action_id})
                    await db.execute(text("UPDATE player_binding SET turn_status = 'turn_ended' "
                                          "WHERE session_id = :s AND hero_id = :h"), {"s": sid, "h": hero_id})
                    await publish(db, sid, "all", "dice.rolled", {
                        "hero_id": hero_id, "hero_name": content.heroes_catalog()[hero_id]["name"].split()[0],
                        "dice": dice, "mode": mode, "label": parsed["card"].get("label", "")})
                await advance(db, sid)
                await push_states(db, sid)


# ---------------------------------------------------------------------------------- разрешение исходов
async def _resolve_turn(db: AsyncSession, session: dict[str, Any]) -> None:
    sid = session["id"]
    scenario = world.scenario_of(session)
    present = {p["hero_id"] for p in await awaited(db, sid)}
    actions = await world.rows(db, "SELECT * FROM action WHERE session_id = :s AND status = 'confirmed' ORDER BY id", s=sid)
    for action in actions:
        parsed = json.loads(action["parsed_json"])
        hero_id = action["hero_id"]
        if hero_id not in present or ("preroll" not in parsed and not parsed.get("auto_success")):   # не бросил: держится
            await db.execute(text("UPDATE action SET status = 'rejected' WHERE id = :i"), {"i": action["id"]})
            continue
        partners = [h for h, v in parsed.get("consents", {}).items() if v == "accept"]
        participants = [hero_id, *partners]
        resolver = resolve.RESOLVERS.get(parsed["action_type"], resolve._resolve_free)
        bleed_loss = await resolve.bleeding_before_action(db, sid, hero_id)
        with dice_provider.prerolled(parsed.get("preroll")):
            result = await resolver(db, session, scenario, action, parsed, participants)
        if await resolve.bleed(db, sid, hero_id, bleed_loss):
            result.setdefault("effects", []).append("hero dead")
        if bleed_loss:
            result.setdefault("effects", []).append(f"bleeding: -{bleed_loss}")
        await db.execute(text("UPDATE action SET status = 'resolved' WHERE id = :i"), {"i": action["id"]})
        if result.get("no_roll"):
            await resolve.announce_line(db, session, result["text"])
        else:
            engine_result = await resolve._engine_result(db, session, scenario, result)
            await turn_ai.store_outcome(db, session, engine_result, result)       # рассказ строится один на весь ход
    planned = await _plan_enemy_attacks(db, session)
    await db.execute(text("UPDATE game_session SET round_phase = 'defending' WHERE id = :s"), {"s": sid})
    await publish(db, sid, "all", "turn.phase", {"phase": "defending" if planned else "resolved", "round": session["round_no"]})


async def _plan_enemy_attacks(db: AsyncSession, session: dict[str, Any]) -> int:
    """Каждый враг на ногах, вступивший в бой, бьёт одного героя в своей зоне: насмешника, иначе того, кто его ударил,
    иначе первого по списку. «Боевой рёв» заставляет одного врага пропустить удар."""
    sid = session["id"]
    heroes = [h for h in await world.all_hero_rows(db, sid) if not rules.is_dead(h["hp"])]
    states = {h["hero_id"]: abilities.normalized(h["abilities"]) for h in heroes}
    planned = 0
    for npc in await world.npc_rows(db, sid):
        st = npc["state"]
        if npc["attitude"] != "hostile" or st.get("state") != "engaged" or not combat_rules.can_retaliate(st):
            continue
        here = [h["hero_id"] for h in heroes if h["zone_id"] == st.get("zone")]
        if not here:
            continue
        skipper = next((h for h in here if states[h]["self"].get("flags", {}).get("enemy_skips_attack")), None)
        if skipper:                                                    # рёв сработал: этот враг не бьёт в этом ходу
            states[skipper]["self"]["flags"].pop("enemy_skips_attack")
            await ability_use.save_state(db, sid, skipper, states[skipper])
            continue
        taunter = next((h for h in here if states[h]["self"].get("flags", {}).get("taunt")), None)
        target = taunter or (st.get("last_attacker") if st.get("last_attacker") in here else here[0])
        st.pop("last_attacker", None)
        await world.save_npc_state(db, sid, npc["id"], st)
        await db.execute(text("INSERT INTO turn_defense (session_id, round_no, enemy_id, hero_id) VALUES (:s, :r, :e, :h)"),
                         {"s": sid, "r": session["round_no"], "e": npc["id"], "h": target})
        await publish(db, sid, f"hero:{target}", "defense.request", {"enemy": npc["name"], "button": "ЗАЩИТА 1d20"})
        planned += 1
    return planned


# --------------------------------------------------------------------------------------------- защита
async def defense_roll(db: AsyncSession, session: dict[str, Any], player: dict[str, Any]) -> None:
    """Кнопка защиты: герой бросает защиту от одного из атаковавших его врагов, урон виден сразу."""
    sid, hero_id = session["id"], player["hero_id"]
    if session["round_phase"] != "defending":
        raise SagaError("not_found", "Сейчас защищаться не от кого")
    rows = await pending_defenses(db, sid, hero_id)
    if not rows:
        raise SagaError("not_found", "Вас никто не атакует")
    await _do_defense(db, session, rows[0], bonuses=True)
    await advance(db, sid)


async def _do_defense(db: AsyncSession, session: dict[str, Any], row: dict[str, Any], *, bonuses: bool) -> None:
    sid = session["id"]
    scenario = world.scenario_of(session)
    async with atomic(db):
        enemy = await world.npc_row(db, sid, row["enemy_id"])
        hero = await world.hero_row(db, sid, row["hero_id"])
        if enemy and hero and not rules.is_dead(hero["hp"]) and combat_rules.can_retaliate(enemy["state"]):
            await resolve.defend_hero(db, session, scenario, row["hero_id"], enemy, bonuses=bonuses)
        await db.execute(text("UPDATE turn_defense SET status = 'done' WHERE id = :i"), {"i": row["id"]})


async def _auto_defend_absent(db: AsyncSession, session: dict[str, Any]) -> None:
    """Ушедшие, ведомые диктором и павшие не нажмут кнопку: защиту за живых бросает сервер без бонусов."""
    sid = session["id"]
    present = {p["hero_id"] for p in await awaited(db, sid)}
    for row in await pending_defenses(db, sid):
        if row["hero_id"] not in present:
            await _do_defense(db, session, row, bonuses=False)


# ------------------------------------------------------------------------------------- пропуск хоста
async def skip_hero(db: AsyncSession, session: dict[str, Any], hero_id: str) -> None:
    """Хост пропускает молчащего героя: он осторожно держится без броска; защиту за него бросает сервер без бонусов."""
    sid = session["id"]
    if session["status"] != "playing":
        raise SagaError("invalid_state", "Сага ещё не началась")
    me = await world.row(db, "SELECT turn_status FROM player_binding WHERE session_id = :s AND hero_id = :h", s=sid, h=hero_id)
    if not me:
        raise SagaError("not_found", "Нет такого героя")
    phase = session["round_phase"]
    name = content.heroes_catalog()[hero_id]["name"].split()[0]
    if me["turn_status"] in GONE:
        return                                           # погибшего ход не ждёт
    if phase == "defending":
        for row in await pending_defenses(db, sid, hero_id):
            await _do_defense(db, session, row, bonuses=False)
    async with atomic(db):
        if phase in ("declaring", "rolling") and me["turn_status"] not in GONE:
            await db.execute(text("UPDATE action SET status = 'rejected' WHERE session_id = :s AND hero_id = :h "
                                  "AND status IN ('draft', 'confirmed')"), {"s": sid, "h": hero_id})
            await db.execute(text("UPDATE player_binding SET turn_status = 'turn_ended' WHERE session_id = :s AND hero_id = :h"),
                             {"s": sid, "h": hero_id})
        await resolve.announce_line(db, session, f"{name} пропускает ход: осторожно держится, не рискуя.")
    await advance(db, sid)


# -------------------------------------------------------------------------------------- конец хода
async def _finish_turn(db: AsyncSession, session: dict[str, Any]) -> None:
    sid = session["id"]
    scenario = world.scenario_of(session)
    await ability_use.end_of_turn(db, sid)
    await resolve.end_of_turn_world(db, sid, scenario)
    await db.execute(text("DELETE FROM turn_defense WHERE session_id = :s"), {"s": sid})
    await db.execute(text("UPDATE player_binding SET turn_status = 'idle' WHERE session_id = :s "
                          "AND turn_status NOT IN ('downed', 'unconscious')"), {"s": sid})
    await db.execute(text("UPDATE game_session SET round_phase = 'declaring' WHERE id = :s"), {"s": sid})
    fresh = await _fresh(db, sid)
    await publish(db, sid, "all", "turn.phase", {"phase": "declaring", "round": fresh["round_no"]})
    await autosave(db, sid)
