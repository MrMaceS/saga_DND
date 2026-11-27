"""Два общих запроса ИИ за ход (раздел 2): №1 разбор заявок, №2 описание исходов.
Сеть ходит БЕЗ замка сессии; замок берётся только на короткую запись. Любой сбой, лимит или мусор в ответе
не останавливает игру: берётся локальный разбор и шаблонные тексты, а испорченный блок меняется только у одного игрока."""
import asyncio
import json
import logging
import random
from typing import Any

from sqlalchemy import text

from app.ai import blocks as ai_blocks
from app.ai.fallback import narrator_fallback
from app.ai.queue import RateLimited, ai_queue
from app.ai.service import get_ai_client
from app.ai.turn import narrate_turn as ai_narrate, parse_turn
from app.config import settings
from app.db.engine import async_session
from app.engine import items as item_rules
from app.services import actions, world
from app.services.sync import atomic, publish, push_states, session_lock

logger = logging.getLogger(__name__)
PARSING: set[str] = set()                       # сессии, у которых прямо сейчас идёт запрос №1
SAFE_KEYS = ("advantage", "disadvantage", "edge_reason", "high_stakes", "pure_d20", "check_kind", "capture")
FOLLOW_TYPES = ("free_improvisation",)           # только неопознанное локально действие берёт тип и цели у ИИ


def parse_enabled(sid: str) -> bool:
    return get_ai_client() is not None and ai_queue.remaining(sid) > 0


# ------------------------------------------------------------------------------------- запрос №1
def merge_parse(local: dict[str, Any], ai: dict[str, Any]) -> dict[str, Any]:
    """Склейка локального разбора с ответом ИИ. Булевы пометки (преимущество, помеха, ставка, чистый d20, плен, вид
    проверки) берутся у ИИ всегда; тип, цели и характеристику ИИ меняет только там, где локальный разбор не опознал
    действие. needs_roll=false сервер принимает лишь для свободной безопасной затеи."""
    merged = dict(local)
    for key in SAFE_KEYS:
        if ai.get(key) not in (None, False, "") or key in ("advantage", "disadvantage"):
            merged[key] = ai.get(key)
    if local.get("action_type") in FOLLOW_TYPES and ai.get("action_type") in actions.ACTION_LABELS:
        for key in ("action_type", "target_zone", "target_task", "target_hero", "target_item", "target_enemy",
                    "required_stat", "intent", "uses_ability", "needs_consent_from"):
            if ai.get(key) not in (None, [], ""):
                merged[key] = ai[key]
    merged["hero_id"] = local["hero_id"]                                    # подмена героя невозможна
    safe_free = merged.get("action_type") == "free_improvisation" and not merged.get("high_stakes") \
        and not merged.get("capture") and not merged.get("uses_ability")
    merged["auto_success"] = bool(ai.get("needs_roll") is False and safe_free)
    return merged


async def build_parse_players(db, session: dict[str, Any]) -> list[dict[str, Any]]:
    sid = session["id"]
    present = {p["hero_id"] for p in await world.rows(
        db, "SELECT hero_id FROM player_binding WHERE session_id = :s AND status = 'active' AND hero_id IS NOT NULL", s=sid)}
    out = []
    for a in await world.rows(db, "SELECT * FROM action WHERE session_id = :s AND status = 'confirmed' ORDER BY id", s=sid):
        if a["hero_id"] in present:
            out.append({"action_id": a["id"], "hero_id": a["hero_id"], "text": a["raw_text"],
                        "context": await actions.build_context(db, session, a["hero_id"])})
    return out


async def run_parse(sid: str) -> None:
    """Фон: запрос №1 по заявкам всех, затем ход идёт к броскам. Что бы ни случилось, фаза не зависает."""
    from app.services import turns
    results: dict[str, dict[str, Any]] = {}
    try:
        async with async_session() as db:
            session = await world.row(db, "SELECT * FROM game_session WHERE id = :s", s=sid)
            players = await build_parse_players(db, session) if session else []
        client = get_ai_client()
        if players and client is not None:
            try:
                results = await ai_queue.run(sid, lambda: asyncio.wait_for(
                    parse_turn(client, settings.model_interpreter, players), timeout=settings.ai_interpret_deadline_s))
            except RateLimited:
                logger.warning("лимит запросов ИИ: разбор заявок остаётся локальным")
            except Exception as e:                     # noqa: BLE001: таймаут, 404, лимит провайдера, мусор
                logger.warning("разбор заявок ИИ не ответил (%s: %s)", type(e).__name__, str(e)[:160])
    finally:
        async with session_lock(sid):
            async with async_session() as db:
                session = await world.row(db, "SELECT * FROM game_session WHERE id = :s", s=sid)
                if session and session["round_phase"] == "parsing":
                    async with atomic(db):
                        await apply_parse(db, session, results)
                        await turns._begin_rolling(db, session)
                    await turns.advance(db, sid)
                    await push_states(db, sid)
        PARSING.discard(sid)


async def apply_parse(db, session: dict[str, Any], results: dict[str, dict[str, Any]]) -> None:
    """Применяет проверенные разборы ИИ: карточка пересобирается сервером; если она стала хуже, остаётся прежняя."""
    sid = session["id"]
    scenario = world.scenario_of(session)
    for a in await world.rows(db, "SELECT * FROM action WHERE session_id = :s AND status = 'confirmed'", s=sid):
        ai = results.get(a["hero_id"])
        if not ai:
            continue
        local = json.loads(a["parsed_json"])
        merged = merge_parse(local, ai)
        hs = await world.hero_row(db, sid, a["hero_id"])
        card = await actions._make_card(db, session, scenario, hs, dict(merged), a["raw_text"])
        if not card.get("roll_required") or not card.get("is_possible", True) or card.get("needs_clarification"):
            if merged.get("auto_success") and card.get("is_possible", True) and not card.get("needs_clarification"):
                pass
            else:
                continue
        merged["card"] = card
        await db.execute(text("UPDATE action SET parsed_json = :p WHERE id = :i"),
                         {"p": json.dumps(merged, ensure_ascii=False), "i": a["id"]})


# ------------------------------------------------------------------------------------- запрос №2
async def store_outcome(db, session: dict[str, Any], engine_result: dict[str, Any], res: dict[str, Any]) -> None:
    """Исход действия ждёт общего запроса №2 в конце хода."""
    payload = {"engine": engine_result, "hero_id": res["hero_id"],
               "participants": res.get("participants", [res["hero_id"]]), "revealed": res.get("revealed", [])}
    await db.execute(text("INSERT INTO story_event (session_id, round_no, type, payload_json, public_text) "
                          "VALUES (:s, :r, 'outcome', :p, '')"),
                     {"s": session["id"], "r": session["round_no"], "p": json.dumps(payload, ensure_ascii=False)})


async def collect_turn(db, session: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    sid, rnd = session["id"], session["round_no"]
    rows = await world.rows(db, "SELECT payload_json FROM story_event WHERE session_id = :s AND type = 'outcome' "
                                "AND round_no = :r ORDER BY id", s=sid, r=rnd)
    prev = await world.rows(db, "SELECT public_text FROM story_event WHERE session_id = :s AND type = 'defense' "
                                "AND round_no = :r ORDER BY id", s=sid, r=rnd - 1)
    return [json.loads(r["payload_json"]) for r in rows], [p["public_text"] for p in prev if p["public_text"]]


def build_payload(session: dict[str, Any], outcomes: list[dict[str, Any]], previous_defense: list[str]) -> dict[str, Any]:
    base = outcomes[0]["engine"]
    players = []
    for o in outcomes:
        e = o["engine"]
        players.append({"hero_id": o["hero_id"], "name": e["hero_profile"]["name"], "title": e["hero_profile"].get("title"),
                        "action": e["action"], "outcome": e["outcome"], "share": e.get("share"), "effects": e["effects"],
                        "revealed": o["revealed"], "clock_phrases": e.get("clock_phrases", []),
                        "shared_with": [h for h in o["participants"] if h != o["hero_id"]]})
    return {"turn": session["round_no"], "players": players, "previous_defense": previous_defense,
            "scene_facts": base.get("scene_facts", []), "enemy_facts": base.get("enemy_facts", {}),
            "world": base.get("world"), "recent": base.get("recent", []), "cruelty": base.get("cruelty", "restrained")}


def template_turn(outcomes: list[dict[str, Any]], rng: random.Random | None = None) -> dict[str, Any]:
    """Шаблонный рассказ без ИИ: общая фраза из реплик всех, личный блок каждому."""
    rng = rng or random.Random()
    lines, blocks_out = [], {}
    for o in outcomes:
        t = narrator_fallback(o["engine"], rng)
        lines.append(t["public"])
        blocks_out[o["hero_id"]] = t["private"].get(o["hero_id"]) or t["public"]
    return {"public": " ".join(lines), "blocks": blocks_out}


def assemble(outcomes: list[dict[str, Any]], ai: dict[str, Any] | None) -> dict[str, Any]:
    """Склейка ответа ИИ с шаблонами. Блок каждого игрока проверяется отдельно: испорченный (мусор, запрещённые слова,
    пересказ чужой находки) заменяется шаблоном только у него; испорченный общий рассказ только общий шаблон."""
    base = template_turn(outcomes)
    private = {o["hero_id"]: o["revealed"] for o in outcomes}
    result = {"public": base["public"], "blocks": dict(base["blocks"]), "replaced": [], "items": []}
    if ai is None:
        return result
    all_private = [line for lines in private.values() for line in lines]
    problem = ai_blocks.check_public(ai.get("public", ""), all_private)
    if problem is None:
        result["public"] = ai["public"].strip()
    else:
        result["replaced"].append(("public", problem))
    for hero_id in private:
        text_ = ai.get("blocks", {}).get(hero_id)
        others = [line for h, lines in private.items() if h != hero_id for line in lines]
        problem = ai_blocks.check_block(text_ or "", others)
        if problem is None:
            result["blocks"][hero_id] = text_.strip()
        else:
            result["replaced"].append((hero_id, problem))
    result["items"] = ai.get("items", [])
    return result


async def narrate_turn(sid: str, round_no: int) -> None:
    """Фон: запрос №2 по исходам всех игроков хода; публикация рассказа, блоков и предметов."""
    async with async_session() as db:
        session = await world.row(db, "SELECT * FROM game_session WHERE id = :s", s=sid)
        if not session:
            return
        outcomes, previous = await collect_turn(db, {**session, "round_no": round_no})
    if not outcomes:
        return
    ai = None
    client = get_ai_client()
    if client is not None:
        payload = build_payload({"round_no": round_no}, outcomes, previous)
        try:
            ai = await ai_queue.run(sid, lambda: asyncio.wait_for(
                ai_narrate(client, settings.model_narrator, payload), timeout=settings.ai_narrate_deadline_s))
        except RateLimited:
            logger.warning("лимит запросов ИИ: рассказ хода берёт шаблон")
        except Exception as e:                         # noqa: BLE001: таймаут, 404 модели, лимит, мусор
            logger.warning("диктор ИИ не ответил (%s: %s), берём шаблон", type(e).__name__, str(e)[:160])
    out = assemble(outcomes, ai)
    for who, problem in out["replaced"]:
        logger.warning("блок %s заменён шаблоном: %s", who, problem)
    async with session_lock(sid):
        async with async_session() as db:
            async with atomic(db):
                session = await world.row(db, "SELECT * FROM game_session WHERE id = :s", s=sid)
                if out["public"]:
                    await publish(db, sid, "all", "narration.public", {
                        "kind": "public", "round": round_no, "text": out["public"], "turn": True,
                        "hero_id": outcomes[0]["hero_id"], "prompt": "Твои действия?"})
                    await db.execute(text("INSERT INTO story_event (session_id, round_no, type, payload_json, public_text) "
                                          "VALUES (:s, :r, 'narration', '{}', :t)"), {"s": sid, "r": round_no, "t": out["public"]})
                for o in outcomes:
                    owner = o["hero_id"]
                    line = out["blocks"].get(owner)
                    for hid in o["participants"]:
                        mine = line if hid == owner else (" ".join(o["revealed"]) or None)
                        if mine:
                            await publish(db, sid, f"hero:{hid}", "feed.message",
                                          {"kind": "private", "round": round_no, "text": mine})
                if session:
                    await grant_items(db, session, out["items"])
            await push_states(db, sid)


# ------------------------------------------------------------------------------------- предметы от ИИ
def scenario_secrets(scenario: dict[str, Any]) -> list[str]:
    """Тексты, которых нельзя касаться предметами: уровни знания задач и слои правды допроса."""
    texts = [t for task in scenario.get("tasks", []) for t in task.get("levels", {}).values()]
    for npc in scenario.get("npcs", []):
        for r in npc.get("reveals", {}).values():
            texts.append(r["text"] if isinstance(r, dict) else r)
    return [t for t in texts if isinstance(t, str)]


async def grant_items(db, session: dict[str, Any], proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Выдаёт предметы, предложенные ИИ, если сервер их проверил. Лимит на сцену. Возвращает выданные."""
    sid = session["id"]
    hero_ids = [h["hero_id"] for h in await world.all_hero_rows(db, sid)]
    scenario = world.scenario_of(session)
    hidden = scenario_secrets(scenario)
    given = (await world.row(db, "SELECT COUNT(*) AS n FROM ai_item WHERE session_id = :s", s=sid))["n"]
    granted = []
    for p in proposals:
        if given >= settings.ai_items_per_scene:
            logger.warning("лимит предметов от ИИ на сцену исчерпан")
            break
        hs = await world.hero_row(db, sid, p.get("hero_id")) if p.get("hero_id") in hero_ids else None
        item, why = item_rules.validate_item(p, hero_ids=hero_ids, inventory=hs["inventory"] if hs else [],
                                             hidden_texts=hidden, banned_words=ai_blocks.BANNED_WORDS,
                                             secret_names=scenario.get("secret_names", []))
        if item is None:
            logger.warning("предмет от ИИ отклонён: %s (%s)", why, p)
            continue
        inv = [*hs["inventory"], item["name"]]
        await db.execute(text("UPDATE hero_state SET inventory_json = :i WHERE session_id = :s AND hero_id = :h"),
                         {"i": json.dumps(inv, ensure_ascii=False), "s": sid, "h": item["hero_id"]})
        await db.execute(text("INSERT INTO ai_item (session_id, hero_id, name, kind, attack, heal_hp, side_effect, armor, "
                              "note, round_no) VALUES (:s, :h, :n, :k, :a, :hp, :se, :ar, :no, :r)"),
                         {"s": sid, "h": item["hero_id"], "n": item["name"], "k": item["kind"], "a": item["attack"],
                          "hp": item["heal_hp"], "se": item["side_effect"], "ar": item["armor"], "no": item["note"],
                          "r": session["round_no"]})
        await publish(db, sid, f"hero:{item['hero_id']}", "feed.message",
                      {"kind": "private", "round": session["round_no"], "text": f"Ты находишь: {item['name']}."})
        given += 1
        granted.append(item)
    return granted
