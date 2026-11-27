import asyncio
from contextvars import ContextVar
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol
from google import genai

from app.config import settings

logger = logging.getLogger(__name__)


class AIClient(Protocol):
    """Интерфейс клиента ИИ для тестируемости."""

    async def generate(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        response_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]: ...


@dataclass
class AIMetrics:
    """Метрики работы ИИ."""
    total_requests: int = 0
    total_retries: int = 0
    fallback_count: int = 0
    total_time_ms: float = 0.0

    def record(self, duration_ms: float, retries: int, fallback: bool) -> None:
        self.total_requests += 1
        self.total_retries += retries
        self.total_time_ms += duration_ms
        if fallback:
            self.fallback_count += 1

    @property
    def avg_time_ms(self) -> float:
        return self.total_time_ms / self.total_requests if self.total_requests else 0.0

    @property
    def retry_rate(self) -> float:
        return self.total_retries / self.total_requests if self.total_requests else 0.0

    @property
    def fallback_rate(self) -> float:
        return self.fallback_count / self.total_requests if self.total_requests else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_requests": self.total_requests,
            "total_retries": self.total_retries,
            "fallback_count": self.fallback_count,
            "avg_time_ms": round(self.avg_time_ms, 2),
            "retry_rate": round(self.retry_rate, 3),
            "fallback_rate": round(self.fallback_rate, 3),
        }


# Глобальный экземпляр метрик
metrics = AIMetrics()


class GeminiClient:
    """Клиент Gemini: одна короткая попытка без повторов к тому же провайдеру.

    Повтор к перегруженному Gemini (503, таймаут) съедает общий срок ответа, и запасной провайдер не успевает.
    Поэтому любая «провайдерская» ошибка поднимается сразу, а FailoverClient переключает запрос на Groq.
    """

    def __init__(
        self,
        api_key: str | None = None,
        timeout_s: float | None = None,
        max_retries: int = 1,
    ):
        self._api_key = api_key or settings.gemini_api_key
        self._timeout_s = timeout_s or settings.ai_attempt_timeout_s
        self._max_retries = max(1, max_retries)
        self._client = None
        self._no_thinking = False              # модель не принимает thinking_config

    def _get_client(self):
        if self._client is None:
            self._client = genai.Client(api_key=self._api_key)
        return self._client

    async def generate(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        response_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """404 (модель снята), 429 (лимит) и 503 (перегрузка) не повторяются: сразу исключение для переключения."""
        return await self._attempts(self._get_client(), model, system_prompt, user_prompt, temperature,
                                    response_schema, max_tokens)

    async def _attempts(self, client, model, system_prompt, user_prompt, temperature, response_schema, max_tokens):
        last_error: Exception | None = None
        start = time.monotonic()
        attempt = 0
        thinking_retry_used = False
        while attempt < self._max_retries:
            start = time.monotonic()
            try:
                result = await asyncio.wait_for(
                    asyncio.to_thread(
                        self._call_sync,
                        client, model, system_prompt, user_prompt, temperature, response_schema, max_tokens
                    ),
                    timeout=self._timeout_s,
                )
                metrics.record((time.monotonic() - start) * 1000, retries=attempt, fallback=False)
                return result
            except asyncio.TimeoutError:
                metrics.record((time.monotonic() - start) * 1000, retries=attempt, fallback=True)
                logger.warning("Gemini: таймаут %.1f с, отдаём запрос запасному провайдеру", self._timeout_s)
                raise AIProviderBusy(f"Gemini: нет ответа за {self._timeout_s:g} с (TimeoutError)")
            except Exception as e:
                if isinstance(e, AIClientError):
                    last_error = e
                    attempt += 1
                    logger.warning(f"Gemini error (attempt {attempt}/{self._max_retries}): {e}")
                    continue
                elapsed = (time.monotonic() - start) * 1000
                if looks_rate_limited(e):
                    metrics.record(elapsed, retries=attempt, fallback=True)
                    raise AIRateLimited(f"Gemini: лимит или квота исчерпаны ({str(e)[:200]})", parse_retry_after(str(e)))
                if looks_model_gone(e):
                    metrics.record(elapsed, retries=attempt, fallback=True)
                    raise AIModelUnavailable(f"Gemini: модель {model} недоступна ({str(e)[:200]})", suggested_model(str(e)))
                if looks_unavailable(e):
                    metrics.record(elapsed, retries=attempt, fallback=True)
                    raise AIProviderBusy(f"Gemini: сервис недоступен или перегружен ({str(e)[:200]})")
                if not self._no_thinking and not thinking_retry_used and "thinking" in str(e).lower() and looks_fatal(e):
                    self._no_thinking = True          # новая модель не принимает отключение «мыслей»: одна быстрая попытка без них
                    thinking_retry_used = True
                    logger.warning("Gemini: модель не принимает thinking_config, повторяем без него")
                    continue
                if looks_fatal(e):
                    metrics.record(elapsed, retries=attempt, fallback=True)
                    raise AIClientError(f"Gemini: запрос отклонён, повтор не поможет ({str(e)[:200]})")
                last_error = e
                attempt += 1
                logger.warning(f"Gemini error (attempt {attempt}/{self._max_retries}): {e}")

        metrics.record((time.monotonic() - start) * 1000, retries=self._max_retries, fallback=True)
        raise AIClientError(f"Gemini failed after {self._max_retries} attempts: {last_error}")

    def _call_sync(
        self,
        client,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        response_schema: dict[str, Any] | None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Синхронный вызов Gemini (обёрнут в to_thread)."""
        from google.genai import types

        config_kwargs: dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": temperature,
        }
        if max_tokens:
            config_kwargs["max_output_tokens"] = int(max_tokens)
            if not self._no_thinking:
                try:  # «мысли» Gemini тоже тратят лимит выходных токенов: при жёстком лимите отключаем
                    config_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
                except Exception:
                    pass
        if response_schema is not None:
            config_kwargs["response_mime_type"] = "application/json"
            config_kwargs["response_json_schema"] = response_schema

        config = types.GenerateContentConfig(**config_kwargs)

        response = client.models.generate_content(
            model=model,
            contents=user_prompt,
            config=config,
        )

        text = response.text
        if not text:
            raise AIClientError("Empty response from Gemini")

        if response_schema is not None:
            import json
            try:
                return json.loads(text)
            except json.JSONDecodeError as e:
                raise AIClientError(f"Invalid JSON from Gemini: {e}")

        return {"text": text}


class AIClientError(Exception):
    """Ошибка клиента ИИ после всех повторов."""
    pass


# Роль текущего запроса ("interpreter" | "narrator"): по ней запасной провайдер выбирает свою модель,
# даже если у обеих ролей одно и то же имя модели Gemini.
current_role: ContextVar[str | None] = ContextVar("ai_role", default=None)


class AIModelUnavailable(AIClientError):
    """Модель снята с эксплуатации (404 NOT_FOUND). Повторять с тем же названием бессмысленно."""

    def __init__(self, message: str, suggested: str | None = None):
        super().__init__(message)
        self.suggested = suggested


_SUGGESTED_RE = re.compile(r"use\s+models/([A-Za-z0-9._\-]+)", re.I)


def suggested_model(text: str) -> str | None:
    """Достаёт из текста ошибки Google «…please update your code to use models/<имя>»."""
    m = _SUGGESTED_RE.search(text or "")
    return m.group(1) if m else None


def looks_model_gone(error: Exception) -> bool:
    code = getattr(error, "code", None) or getattr(error, "status_code", None)
    text = str(error)
    low = text.lower()
    return code == 404 or "NOT_FOUND" in text or "no longer available" in low or "is not found for api" in low


def looks_fatal(error: Exception) -> bool:
    """Ошибки, которые повтор не исправит: неверный ключ, права, плохой запрос."""
    code = getattr(error, "code", None) or getattr(error, "status_code", None)
    text = str(error)
    return code in (400, 401, 403) or any(k in text for k in ("API_KEY_INVALID", "PERMISSION_DENIED", "UNAUTHENTICATED"))


class AIProviderBusy(AIClientError):
    """503 UNAVAILABLE / перегрузка / таймаут: повтор к тому же провайдеру только съест срок, нужно переключиться."""


def looks_unavailable(error: Exception) -> bool:
    code = getattr(error, "code", None) or getattr(error, "status_code", None)
    text = str(error)
    return code in (500, 502, 503, 504) or "UNAVAILABLE" in text or "overloaded" in text.lower() or text[:5].strip().startswith("503")


class AIRateLimited(AIClientError):
    """Исчерпан лимит запросов или квота провайдера. Повторять сразу бессмысленно: нужно переключиться на другого."""

    def __init__(self, message: str, retry_after: float = 60.0):
        super().__init__(message)
        self.retry_after = retry_after


def parse_retry_after(text: str, default: float = 60.0) -> float:
    """Достаёт «повторите через N секунд» из текста ошибки провайдера."""
    m = re.search(r"retry(?:\s+in|Delay[\"':\s]+)\s*(\d+(?:\.\d+)?)\s*s", text, flags=re.I)
    return float(m.group(1)) if m else default


def looks_rate_limited(error: Exception) -> bool:
    code = getattr(error, "code", None) or getattr(error, "status_code", None)
    text = str(error)
    return code == 429 or "RESOURCE_EXHAUSTED" in text or "429" in text[:40] or "quota" in text.lower()


class MockAIClient:
    """Мок клиента для тестов. Возвращает предзаданные ответы по порядку."""

    def __init__(self, responses: list[dict[str, Any] | Exception]):
        self._responses = list(responses)
        self._calls: list[dict[str, Any]] = []

    async def generate(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        response_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        self._calls.append({
            "model": model,
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "temperature": temperature,
            "response_schema": response_schema,
            "max_tokens": max_tokens,
        })
        if not self._responses:
            raise AIClientError("Mock responses exhausted")
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    @property
    def calls(self) -> list[dict[str, Any]]:
        return self._calls