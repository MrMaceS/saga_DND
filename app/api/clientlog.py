"""Журнал ошибок телефонов и Стола: браузер присылает сюда сбои, чтобы причину было видно в консоли сервера.

Нужен для живых тестов: на Android страница «перезагружалась сама», а в логе сервера были только GET-запросы.
Эндпоинт открыт без токена (телефон мог упасть до входа), поэтому поля обрезаны, а частота ограничена.
"""
import logging
import time
from collections import defaultdict, deque
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

logger = logging.getLogger("saga.client")
router = APIRouter(prefix="/api", tags=["client-log"])

LIMIT_PER_MINUTE = 40
_recent: dict[str, deque[float]] = defaultdict(deque)


class ClientLog(BaseModel):
    model_config = ConfigDict(extra="allow")
    tag: str = "?"
    kind: str = "info"
    message: str = ""


def _clip(value: Any, n: int = 400) -> str:
    return str(value)[:n].replace("\n", " | ")


def allowed(ip: str, now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    q = _recent[ip]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= LIMIT_PER_MINUTE:
        return False
    q.append(now)
    return True


@router.post("/client-log", status_code=204)
async def client_log(body: ClientLog, request: Request) -> None:
    ip = request.client.host if request.client else "?"
    if not allowed(ip):
        return None
    extra = {k: _clip(v, 300) for k, v in list((body.model_extra or {}).items())[:14]}
    level = logging.WARNING if body.kind in ("error", "rejection", "prev-crash", "render") else logging.INFO
    logger.log(level, "[%s] %s %s | %s | %s", ip, _clip(body.tag, 20), _clip(body.kind, 20), _clip(body.message), extra)
    return None
