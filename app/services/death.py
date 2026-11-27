"""Смерть героя (раздел 9): намёк бога один раз на каждую смерть, подсказки духа, потеря сцены.
В БД погибший хранится как turn_status = 'downed' и hp = 0."""
import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.errors import SagaError
from app.engine import content
from app.services import world
from engine import rules


async def register_death(db: AsyncSession, sid: str, hero_id: str) -> str:
    """Герой только что упал на 0 хп: лента получает намёк бога (всем, один раз на эту смерть)."""
    from app.services.sync import publish          # sync импортирует state, а state этот модуль: импорт позже
    session = await world.row(db, "SELECT round_no FROM game_session WHERE id = :s", s=sid)
    n = (await world.row(db, "SELECT COUNT(*) AS n FROM story_event WHERE session_id = :s AND type = 'death'", s=sid))["n"]
    hint = content.god_hint(n)
    await db.execute(text("INSERT INTO story_event (session_id, round_no, type, payload_json, public_text) "
                          "VALUES (:s, :r, 'death', :p, :t)"),
                     {"s": sid, "r": session["round_no"], "p": json.dumps({"hero_id": hero_id}), "t": hint})
    await publish(db, sid, "all", "gods.hint", {"text": hint, "round": session["round_no"]})
    return hint


async def whisper(db: AsyncSession, session: dict[str, Any], player: dict[str, Any], raw: str) -> None:
    """Мёртвый игрок шепчет живым: до 50 знаков, одна реплика за ход (до шага 5 «ход» это один шаг мира)."""
    from app.services.sync import publish
    sid, hero_id = session["id"], player["hero_id"]
    me = await world.hero_row(db, sid, hero_id)
    if not me or not rules.is_dead(me["hp"]):
        raise SagaError("action_unavailable", "Шептать подсказки могут только павшие герои")
    line = rules.clean_spirit_line(raw)
    if line is None:
        raise SagaError("action_unavailable", f"Подсказка духа: от 1 до {rules.SPIRIT_MAX_CHARS} знаков")
    already = await world.row(
        db, "SELECT id FROM story_event WHERE session_id = :s AND type = 'spirit' AND round_no = :r AND payload_json LIKE :h",
        s=sid, r=session["round_no"], h=f'%"hero_id": "{hero_id}"%')
    if already:
        raise SagaError("action_unavailable", "Дух уже шепнул в этот ход")
    name = content.heroes_catalog()[hero_id]["name"].split()[0]
    await db.execute(text("INSERT INTO story_event (session_id, round_no, type, payload_json, public_text) "
                          "VALUES (:s, :r, 'spirit', :p, :t)"),
                     {"s": sid, "r": session["round_no"], "p": json.dumps({"hero_id": hero_id, "hero_name": name}),
                      "t": line})
    payload = {"hero_id": hero_id, "hero_name": name, "text": line, "round": session["round_no"]}
    for h in await world.all_hero_rows(db, sid):
        if not rules.is_dead(h["hp"]) or h["hero_id"] == hero_id:       # живым и самому духу
            await publish(db, sid, f"hero:{h['hero_id']}", "spirit.whisper", payload)
    await publish(db, sid, "table", "spirit.whisper", payload)


async def recent(db: AsyncSession, sid: str, kind: str, limit: int) -> list[dict[str, Any]]:
    rows = await world.rows(db, "SELECT round_no, payload_json, public_text FROM story_event WHERE session_id = :s "
                                "AND type = :k ORDER BY id DESC LIMIT :n", s=sid, k=kind, n=limit)
    out = []
    for r in reversed(rows):
        payload = json.loads(r["payload_json"] or "{}")
        out.append({"round": r["round_no"], "text": r["public_text"], **payload})
    return out


async def scene_is_lost(db: AsyncSession, sid: str) -> bool:
    heroes = await world.all_hero_rows(db, sid)
    return rules.scene_lost([h["hp"] for h in heroes])
