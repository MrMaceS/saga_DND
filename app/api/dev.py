"""Отладочные эндпоинты. Работают только при DEV=1."""
import time

from fastapi import APIRouter
from pydantic import BaseModel

from app.ai.client import metrics
from app.ai.service import get_ai_client
from app.config import settings
from app.domain.errors import SagaError
from app.engine import dice_provider

router = APIRouter(prefix="/api/dev", tags=["dev"])


def _require_dev() -> None:
    if not settings.dev:
        raise SagaError("forbidden", "Только при DEV=1")


class DiceBody(BaseModel):
    values: list[int]


@router.get("/ai-stats")
async def ai_stats():
    _require_dev()
    client = get_ai_client()
    return {**metrics.to_dict(), "providers_configured": settings.provider_order,
            "providers": client.status() if hasattr(client, "status") else [],
            "models": {"gemini": {"interpreter": settings.model_interpreter, "narrator": settings.model_narrator},
                       "groq": {"interpreter": settings.model_groq_interpreter, "narrator": settings.model_groq_narrator}}}


@router.post("/dice")
async def set_dice(body: DiceBody):
    _require_dev()
    dice_provider.set_preset(body.values)
    return {"preset": body.values}


@router.get("/ai-ping")
async def ai_ping():
    """Проверка связи с каждым ИИ-провайдером по отдельности: один короткий запрос, время ответа."""
    _require_dev()
    client = get_ai_client()
    if client is None or not hasattr(client, "providers"):
        return {"ok": False, "reason": "Ключи GEMINI_API_KEY и GROQ_API_KEY не заданы: работает офлайн-режим"}
    results = []
    for p in client.providers:
        start = time.monotonic()
        try:
            out = await p.client.generate(p.models["interpreter"], 'Ответь JSON {"ok": true}', "ping", 0.0,
                                          {"type": "object", "properties": {"ok": {"type": "boolean"}}})
            results.append({"provider": p.name, "ok": True, "model": p.models["interpreter"],
                            "ms": round((time.monotonic() - start) * 1000), "reply": out})
        except Exception as e:
            results.append({"provider": p.name, "ok": False, "model": p.models["interpreter"], "error": str(e)[:300]})
    return {"ok": any(r["ok"] for r in results), "providers": results}
