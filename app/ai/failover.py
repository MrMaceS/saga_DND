"""Связка провайдеров ИИ: Gemini → Groq (порядок задаётся AI_PROVIDERS).

Если основной не отвечает или упёрся в лимит, запрос уходит запасному. После лимита основной «остывает»
(не получает запросов), чтобы игра не ждала таймаутов, и сам возвращается в строй по истечении паузы.
"""
import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from app.ai.client import AIClient, AIClientError, AIModelUnavailable, AIProviderBusy, AIRateLimited, current_role
from app.config import settings

logger = logging.getLogger(__name__)

BREAKER_FAILURES = 2          # подряд неудач до паузы
BREAKER_PAUSE_S = 30.0
MODEL_GONE_PAUSE_S = 600.0     # 404 «модель недоступна»: не мучаем провайдера каждым запросом
BUSY_PAUSE_S = 15.0            # 503 / таймаут: короткая пауза, запросы идут сразу запасному
MIN_BUDGET_SLICE_S = 0.5
MIN_LIMIT_PAUSE_S = 20.0
MAX_LIMIT_PAUSE_S = 600.0


@dataclass
class Provider:
    name: str
    client: AIClient
    models: dict[str, str]                      # роль -> идентификатор модели у этого провайдера
    cooldown_until: float = 0.0
    consecutive_failures: int = 0
    ok: int = 0
    limited: int = 0
    errors: int = 0
    last_error: str = ""


@dataclass
class FailoverClient:
    providers: list[Provider]
    clock: Callable[[], float] = time.monotonic
    last_provider: str = ""
    _role_models: dict[str, str] = field(default_factory=dict)

    def _role_of(self, model: str) -> str:
        role = current_role.get()
        if role in ("interpreter", "narrator"):
            return role
        return "narrator" if model == settings.model_narrator and model != settings.model_interpreter else "interpreter"

    def _available(self) -> list[Provider]:
        now = self.clock()
        ready = [p for p in self.providers if p.cooldown_until <= now]
        if ready:
            return ready
        # все остывают: пробуем того, кто восстановится раньше (лучше попытка, чем гарантированный отказ)
        return sorted(self.providers, key=lambda p: p.cooldown_until)[:1]

    async def generate(self, model: str, system_prompt: str, user_prompt: str, temperature: float,
                       response_schema: dict[str, Any] | None = None,
                       max_tokens: int | None = None) -> dict[str, Any]:
        role = self._role_of(model)
        problems: list[str] = []
        order = self._available()
        deadline = self.clock() + settings.ai_failover_budget_s      # вся цепочка укладывается раньше внешних wait_for
        for idx, provider in enumerate(order):
            left = deadline - self.clock()
            if left < MIN_BUDGET_SLICE_S:
                problems.append(f"{provider.name}: не осталось времени")
                break
            behind = len(order) - idx - 1
            # у провайдера, за которым есть запасной, срок короче: запасной обязан успеть
            slice_s = min(settings.ai_attempt_timeout_s, left / (behind + 1)) if behind else left
            use_model = provider.models.get(role) or model
            try:
                extra = {"max_tokens": max_tokens} if max_tokens else {}
                result = await asyncio.wait_for(
                    provider.client.generate(use_model, system_prompt, user_prompt, temperature, response_schema, **extra),
                    timeout=max(slice_s, MIN_BUDGET_SLICE_S))
            except (AIProviderBusy, asyncio.TimeoutError) as e:
                provider.errors += 1
                provider.last_error = str(e) or "TimeoutError"
                provider.cooldown_until = self.clock() + BUSY_PAUSE_S
                problems.append(f"{provider.name}: перегружен или не ответил")
                logger.warning("%s: перегрузка/таймаут, пауза %.0f с, сразу переключаемся: %s", provider.name, BUSY_PAUSE_S, provider.last_error[:120])
                continue
            except AIRateLimited as e:
                provider.limited += 1
                provider.last_error = str(e)
                pause = min(max(e.retry_after, MIN_LIMIT_PAUSE_S), MAX_LIMIT_PAUSE_S)
                provider.cooldown_until = self.clock() + pause
                problems.append(f"{provider.name}: лимит")
                logger.warning("%s: лимит, пауза %.0f с, переключаемся", provider.name, pause)
                continue
            except AIModelUnavailable as e:
                provider.errors += 1
                provider.last_error = str(e)
                provider.cooldown_until = self.clock() + MODEL_GONE_PAUSE_S
                problems.append(f"{provider.name}: модель недоступна")
                logger.error("%s: модель %s недоступна (404), пауза %.0f с, переключаемся%s: %s", provider.name, use_model, MODEL_GONE_PAUSE_S,
                         f"; Google советует {e.suggested}" if getattr(e, "suggested", None) else "", e)
                continue
            except AIClientError as e:
                provider.errors += 1
                provider.consecutive_failures += 1
                provider.last_error = str(e)
                if provider.consecutive_failures >= BREAKER_FAILURES:
                    provider.cooldown_until = self.clock() + BREAKER_PAUSE_S
                    provider.consecutive_failures = 0
                problems.append(f"{provider.name}: {str(e)[:120]}")
                logger.warning("%s: ошибка, переключаемся: %s", provider.name, e)
                continue
            provider.ok += 1
            provider.consecutive_failures = 0
            self.last_provider = provider.name
            return result
        raise AIClientError("Все ИИ-провайдеры недоступны: " + "; ".join(problems))

    def status(self) -> list[dict[str, Any]]:
        now = self.clock()
        return [{"provider": p.name, "models": p.models, "ok": p.ok, "limited": p.limited, "errors": p.errors,
                 "cooling_s": max(0, round(p.cooldown_until - now)), "last_error": p.last_error,
                 "active": p.name == self.last_provider} for p in self.providers]
