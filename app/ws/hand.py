"""WebSocket руки: токен устройства проверяется по БД, состояние фильтруется по герою."""
import asyncio
import logging

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import text

from app.db.engine import async_session
from app.db.repositories import SessionRepository
from app.domain.errors import SagaError
from app.services import commands, turns
from app.services.sync import push_states, replay_since, session_lock
from app.ws.hub import hub

router = APIRouter()
logger = logging.getLogger(__name__)


async def _set_status(session_id: str, token: str, status: str) -> None:
    async with async_session() as db:
        await db.execute(text("UPDATE player_binding SET status = :st WHERE session_id = :s AND device_token = :t"),
                         {"st": status, "s": session_id, "t": token})
        await db.commit()


@router.websocket("/ws/hand/{code}")
async def hand_ws(websocket: WebSocket, code: str, token: str = Query(""), last_seq: int = Query(0)):
    async with async_session() as db:
        repo = SessionRepository(db)
        session = await repo.get_session_by_code(code)
        player = await repo.player_by_token(session["id"], token) if session else None
    if not session or not player:
        await websocket.close(code=4401)
        return
    sid = session["id"]
    await websocket.accept()
    hub.add_hand(token, sid, player["hero_id"], websocket)
    hub.track()
    await hub.detached(_on_connect(websocket, sid, token, last_seq, player))
    try:
        while True:
            msg = await websocket.receive_json()
            await hub.detached(_on_message(websocket, sid, code, token, msg))
    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        if not hub.closing:
            raise                       # отмена не от остановки приложения: пробрасываем как обычно
    except Exception:
        logger.exception("hand ws failed")
    finally:
        hub.untrack()
        hub.busy += 1
        try:
            hub.remove_hand(token, websocket)
            await hub.detached(_on_disconnect(sid, token, code))
        finally:
            hub.busy -= 1


async def _on_connect(websocket: WebSocket, sid: str, token: str, last_seq: int, player: dict) -> None:
    await _set_status(sid, token, "active")
    async with async_session() as db:
        async with session_lock(sid):
            await turns.recover(db, sid)               # сервер перезапускали посреди разбора заявок: фаза не зависает
        if last_seq:
            for event in await replay_since(db, sid, ("all", f"hero:{player['hero_id']}"), last_seq):
                await websocket.send_json(event)
        await push_states(db, sid)


async def _on_message(websocket: WebSocket, sid: str, code: str, token: str, msg: dict) -> None:
    if msg.get("type") in commands.LONG_KINDS:
        # ИИ-вызовы идут БЕЗ замка сессии: остальные игроки действуют параллельно
        try:
            await commands.handle_long_message(sid, token, msg)
        except SagaError as e:
            await websocket.send_json({"type": "error", "seq": 0,
                                       "payload": {"code": e.code, "message": e.detail}})
        except Exception:           # сбой шага мира откатан целиком; соединение игрока остаётся живым
            logger.exception("шаг мира не применён")
            await websocket.send_json({"type": "error", "seq": 0, "payload": {
                "code": "step_failed", "message": "Не вышло применить действие, попробуйте ещё раз"}})
        async with async_session() as db:
            await push_states(db, sid)
        return
    async with session_lock(sid):
        async with async_session() as db:
            repo = SessionRepository(db)
            fresh = await repo.get_session_by_code(code)
            me = await repo.player_by_token(sid, token)
            try:
                await commands.handle_hand_message(db, fresh, me, msg)
            except SagaError as e:
                await db.rollback()
                await websocket.send_json({"type": "error", "seq": 0,
                                           "payload": {"code": e.code, "message": e.detail}})
            except Exception:       # сбой шага (например, защиты) откатан целиком; соединение остаётся живым
                logger.exception("шаг мира не применён")
                await db.rollback()
                await websocket.send_json({"type": "error", "seq": 0, "payload": {
                    "code": "step_failed", "message": "Не вышло применить действие, попробуйте ещё раз"}})
            await push_states(db, sid)


async def _on_disconnect(sid: str, token: str, code: str) -> None:
    async with session_lock(sid):
        async with async_session() as db:
            fresh = await SessionRepository(db).get_session_by_code(code)
            if fresh and fresh["status"] == "playing":
                await _set_status(sid, token, "away")
                await turns.advance(db, sid)               # ушедший ход не задерживает
            await push_states(db, sid)
