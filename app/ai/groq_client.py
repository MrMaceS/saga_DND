"""Клиент Groq (OpenAI-совместимый API). Запасной провайдер: возвращает JSON по тем же схемам, что и Gemini.

Groq принимает режим json_object на всех моделях, а строгие схемы только на части. Поэтому схему мы
кладём в системное сообщение, а ответ всё равно проверяет Pydantic на стороне приложения.
"""
import asyncio
import json
import logging
import re
import time
from typing import Any

import httpx

from app.ai.client import AIClientError, AIRateLimited, metrics
from app.config import settings

logger = logging.getLogger(__name__)


class GroqClient:
    def __init__(self, api_key: str | None = None, base_url: str | None = None, timeout_s: float | None = None,
                 max_retries: int = 2, transport: httpx.AsyncBaseTransport | None = None):
        self._api_key = api_key or settings.groq_api_key
        self._base_url = (base_url or settings.groq_base_url).rstrip("/")
        self._timeout_s = timeout_s or max(settings.ai_attempt_timeout_s, 5.0)
        self._max_retries = max_retries
        self._transport = transport

    async def generate(self, model: str, system_prompt: str, user_prompt: str, temperature: float,
                       response_schema: dict[str, Any] | None = None,
                       max_tokens: int | None = None) -> dict[str, Any]:
        system = system_prompt
        body: dict[str, Any] = {"model": model, "temperature": max(temperature, 0.01), "messages": []}
        if response_schema is not None:
            body["response_format"] = {"type": "json_object"}
            system += ("\n\nОтветь ТОЛЬКО одним JSON-объектом, строго по этой JSON Schema, без пояснений и без markdown:\n"
                       + json.dumps(response_schema, ensure_ascii=False))
        if max_tokens:
            body["max_tokens"] = int(max_tokens)
        body["messages"] = [{"role": "system", "content": system}, {"role": "user", "content": user_prompt}]

        last_error: Exception | None = None
        start = time.monotonic()
        async with httpx.AsyncClient(transport=self._transport, timeout=self._timeout_s) as http:
            for attempt in range(self._max_retries):
                try:
                    resp = await http.post(f"{self._base_url}/chat/completions", json=body,
                                           headers={"Authorization": f"Bearer {self._api_key}"})
                except (httpx.TimeoutException, httpx.TransportError) as e:
                    last_error = e
                    logger.warning("Groq сеть/таймаут (попытка %s/%s): %s", attempt + 1, self._max_retries, e)
                    await asyncio.sleep(0.3 * (attempt + 1))
                    continue
                if resp.status_code == 429:
                    retry = float(resp.headers.get("retry-after", "60") or 60)
                    metrics.record((time.monotonic() - start) * 1000, retries=attempt, fallback=True)
                    raise AIRateLimited("Groq: лимит запросов исчерпан", retry)
                if resp.status_code >= 500:
                    last_error = AIClientError(f"Groq {resp.status_code}")
                    await asyncio.sleep(0.3 * (attempt + 1))
                    continue
                if resp.status_code >= 400:   # неверный ключ или модель: повторы бесполезны
                    detail = resp.text[:200]
                    metrics.record((time.monotonic() - start) * 1000, retries=attempt, fallback=True)
                    raise AIClientError(f"Groq {resp.status_code}: {detail}")
                try:
                    content = resp.json()["choices"][0]["message"]["content"]
                except (KeyError, IndexError, ValueError) as e:
                    last_error = e
                    continue
                metrics.record((time.monotonic() - start) * 1000, retries=attempt, fallback=False)
                if response_schema is None:
                    return {"text": content}
                return self._parse_json(content)
        metrics.record((time.monotonic() - start) * 1000, retries=self._max_retries, fallback=True)
        raise AIClientError(f"Groq failed after {self._max_retries} attempts: {last_error}")

    @staticmethod
    def _parse_json(content: str) -> dict[str, Any]:
        text = content.strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise AIClientError(f"Invalid JSON from Groq: {e}")
        if not isinstance(data, dict):
            raise AIClientError("Groq вернул не объект JSON")
        return data
