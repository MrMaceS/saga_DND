"""Жизненный цикл вечера: старт саги и кат-сцены. Разрешение действий — в app.services.resolve (Free-Flow)."""
import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.repositories import SessionRepository
from app.domain.errors import SagaError
from app.engine import content
from app.engine.scenario_loader import initialize_scenario
from app.services import world
from app.services.savegame import autosave, scene_start_save
from app.services.sync import publish, push_states
from engine import rules

logger = logging.getLogger(__name__)


async def _fresh(db: AsyncSession, sid: str) -> dict[str, Any]:
    return await world.row(db, "SELECT * FROM game_session WHERE id = :s", s=sid)


# ----------------------------------------------------------------- старт
async def start_session(db: AsyncSession, session: dict[str, Any]) -> None:
    if session["status"] != "lobby":
        raise SagaError("invalid_state", "Сага уже началась")
    repo = SessionRepository(db)
    players = await repo.players(session["id"])
    if len(players) < 2:
        raise SagaError("not_ready", "Нужно минимум 2 игрока")
    waiting = [p["player_name"] for p in players if not (p["hero_id"] and p["ready"] and p["sworn_oath"])]
    if waiting:
        raise SagaError("not_ready", "Не готовы: " + ", ".join(waiting))

    sid = session["id"]
    scenario = await initialize_scenario(db, sid, session["story_id"],
                                         [{"hero_id": p["hero_id"], "player_name": p["player_name"]} for p in players])
    await db.execute(text("UPDATE game_session SET status = 'playing', round_no = 1, round_phase = 'declaring', "
                          "scene_no = 1, player_count = :n WHERE id = :s"), {"n": len(players), "s": sid})
    await db.execute(text("UPDATE player_binding SET turn_status = 'idle' WHERE session_id = :s"), {"s": sid})
    await db.commit()
    # Порядок: пролог саги (только в первый вечер), затем открытие сцены. Стол проигрывает их по очереди.
    cutscenes = scenario.get("cutscenes", [])
    first_evening = session.get("evening_no", 1) == 1
    for trigger in ("intro", "scene_start"):
        for cs in cutscenes:
            if cs["trigger"] == trigger and (trigger != "intro" or first_evening):
                await play_cutscene(db, sid, cs["id"], 1)
    await scene_start_save(db, sid)
    await autosave(db, sid)
    await push_states(db, sid)


async def play_cutscene(db: AsyncSession, sid: str, cutscene_id: str, round_no: int, extra_text: str | None = None) -> None:
    payload = content.cutscene_payload(cutscene_id)
    if not payload:
        logger.warning("Нет данных кат-сцены %s", cutscene_id)
        return
    await publish(db, sid, "table", "cutscene.play", payload)
    narration = " ".join(s["text"] for s in payload["subtitles"])
    await publish(db, sid, "all", "narration.public", {"kind": "cutscene", "cutscene_id": cutscene_id,
                                                       "round": round_no, "text": narration})
    await db.execute(text("INSERT INTO story_event (session_id, round_no, type, payload_json, public_text) "
                          "VALUES (:s, :r, 'cutscene', :p, :t)"),
                     {"s": sid, "r": round_no, "p": json.dumps({"id": cutscene_id}), "t": narration})
    await db.commit()


# ------------------------------------------------------------ совместимость
# В Free-Flow нет барьера «Закончить ход»: команды оставлены пустыми обработчиками для старых клиентов и контрактов.
async def end_turn(db: AsyncSession, session: dict[str, Any], player: dict[str, Any]) -> None:
    return None


async def unend_turn(db: AsyncSession, session: dict[str, Any], player: dict[str, Any]) -> None:
    return None


async def maybe_resolve(db: AsyncSession, sid: str) -> bool:
    return False


async def apply_wound(db: AsyncSession, session: dict[str, Any], hero_id: str, severity: rules.Severity,
                      part: rules.BodyPart) -> None:
    from app.services import resolve
    await resolve.apply_wound(db, session, hero_id, severity, part)
