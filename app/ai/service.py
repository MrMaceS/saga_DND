"""Выбор ИИ-клиента: связка Gemini → Groq по ключам из настроек, иначе офлайн-режим (клиент None)."""
from app.ai.client import AIClient, GeminiClient
from app.ai.failover import FailoverClient, Provider
from app.ai.groq_client import GroqClient
from app.config import settings

_client: FailoverClient | None = None
_override: AIClient | None = None  # подмена в тестах


def build_failover() -> FailoverClient | None:
    providers: list[Provider] = []
    for name in settings.provider_order:
        if name == "gemini":
            providers.append(Provider("gemini", GeminiClient(),
                                      {"interpreter": settings.model_interpreter, "narrator": settings.model_narrator}))
        elif name == "groq":
            providers.append(Provider("groq", GroqClient(),
                                      {"interpreter": settings.model_groq_interpreter, "narrator": settings.model_groq_narrator}))
    return FailoverClient(providers) if providers else None


def get_ai_client() -> AIClient | None:
    global _client
    if _override is not None:
        return _override
    if not settings.ai_enabled:
        return None
    if _client is None:
        _client = build_failover()
    return _client


def set_ai_client_for_tests(client: AIClient | None) -> None:
    global _override
    _override = client


def reset_cached_client() -> None:
    global _client
    _client = None
