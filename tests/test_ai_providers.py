"""Связка Gemini и Groq: запасной провайдер, лимиты, остывание, порядок и настройки."""
import asyncio
import json

import httpx
import pytest

from app.ai import service
from app.ai.client import current_role, AIClientError, AIRateLimited, GeminiClient, MockAIClient
from app.ai.failover import BREAKER_PAUSE_S, FailoverClient, Provider
from app.ai.groq_client import GroqClient
from app.ai.interpreter import build_interpreter_context
from app.ai.turn import parse_turn
from app.config import Settings, settings

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}}


def run(coro):
    return asyncio.run(coro)


def groq(handler, **kw):
    return GroqClient(api_key="gk", base_url="https://groq.test/openai/v1", transport=httpx.MockTransport(handler), **kw)


def reply(content, status=200, headers=None):
    return httpx.Response(status, json={"choices": [{"message": {"content": content}}]}, headers=headers)


# ----------------------------------------------------------- GroqClient
def test_groq_sends_openai_style_request_and_parses_json():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"], seen["auth"], seen["body"] = str(request.url), request.headers["authorization"], json.loads(request.content)
        return reply('{"ok": true}')

    out = run(groq(handler).generate("llama-x", "Система", "Пользователь", 0.0, SCHEMA))
    assert out == {"ok": True}
    assert seen["url"] == "https://groq.test/openai/v1/chat/completions" and seen["auth"] == "Bearer gk"
    body = seen["body"]
    assert body["model"] == "llama-x" and body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["role"] == "system" and '"ok"' in body["messages"][0]["content"]   # схема в промте
    assert "JSON" in body["messages"][0]["content"]                                               # требование режима json_object
    assert body["messages"][1] == {"role": "user", "content": "Пользователь"}
    assert body["temperature"] > 0


def test_groq_strips_markdown_fences():
    assert run(groq(lambda r: reply('```json\n{"ok": false}\n```')).generate("m", "s", "u", 0.5, SCHEMA)) == {"ok": False}


def test_groq_without_schema_returns_text():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return reply("просто текст")

    assert run(groq(handler).generate("m", "s", "u", 0.7)) == {"text": "просто текст"}
    assert "response_format" not in seen["body"]


def test_groq_rate_limit_is_reported_with_retry_after():
    with pytest.raises(AIRateLimited) as e:
        run(groq(lambda r: httpx.Response(429, headers={"retry-after": "42"}, json={})).generate("m", "s", "u", 0.0, SCHEMA))
    assert e.value.retry_after == 42


def test_groq_retries_server_errors_then_fails():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, json={})

    with pytest.raises(AIClientError):
        run(groq(handler, max_retries=2).generate("m", "s", "u", 0.0, SCHEMA))
    assert len(calls) == 2


def test_groq_bad_key_or_model_is_not_retried():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(401, json={"error": {"message": "invalid key"}})

    with pytest.raises(AIClientError) as e:
        run(groq(handler).generate("m", "s", "u", 0.0, SCHEMA))
    assert len(calls) == 1 and "401" in str(e.value)


def test_groq_invalid_json_is_an_error():
    with pytest.raises(AIClientError):
        run(groq(lambda r: reply("не json")).generate("m", "s", "u", 0.0, SCHEMA))
    with pytest.raises(AIClientError):
        run(groq(lambda r: reply("[1, 2]")).generate("m", "s", "u", 0.0, SCHEMA))


# --------------------------------------------------- Gemini: лимит = переключение
def test_gemini_quota_error_becomes_rate_limited_without_retries():
    calls = []

    class QuotaError(Exception):
        code = 429

    class Boom:
        class models:
            @staticmethod
            def generate_content(**kw):
                calls.append(1)
                raise QuotaError("RESOURCE_EXHAUSTED. Please retry in 33s.")

    client = GeminiClient(api_key="k", timeout_s=5, max_retries=3)
    client._client = Boom()
    with pytest.raises(AIRateLimited) as e:
        run(client.generate("m", "s", "u", 0.0, SCHEMA))
    assert len(calls) == 1 and e.value.retry_after == 33


# ------------------------------------------------------------- Failover
class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def make(primary, secondary, clock=None):
    return FailoverClient([Provider("gemini", primary, {"interpreter": "g-int", "narrator": "g-nar"}),
                           Provider("groq", secondary, {"interpreter": "q-int", "narrator": "q-nar"})],
                          clock=clock or Clock())


def test_primary_is_used_while_healthy():
    a, b = MockAIClient([{"ok": 1}]), MockAIClient([{"ok": 2}])
    f = make(a, b)
    assert run(f.generate(settings.model_interpreter, "s", "u", 0.0, SCHEMA)) == {"ok": 1}
    assert len(b.calls) == 0 and f.last_provider == "gemini"


def test_rate_limit_switches_to_secondary_and_primary_cools_down():
    clock = Clock()
    a = MockAIClient([AIRateLimited("лимит", 90), {"ok": "gemini-вернулся"}])
    b = MockAIClient([{"ok": "groq-1"}, {"ok": "groq-2"}])
    f = make(a, b, clock)
    assert run(f.generate(settings.model_interpreter, "s", "u", 0.0, SCHEMA)) == {"ok": "groq-1"}
    assert f.last_provider == "groq" and f.providers[0].limited == 1
    assert run(f.generate(settings.model_interpreter, "s", "u", 0.0, SCHEMA)) == {"ok": "groq-2"}
    assert len(a.calls) == 1                                      # Gemini отдыхает, к нему не ходим
    clock.now += 91                                               # пауза закончилась
    assert run(f.generate(settings.model_interpreter, "s", "u", 0.0, SCHEMA)) == {"ok": "gemini-вернулся"}
    assert f.last_provider == "gemini"


def test_plain_error_falls_back_and_breaker_opens_after_repeated_failures():
    clock = Clock()
    a = MockAIClient([AIClientError("упал"), AIClientError("упал")])
    b = MockAIClient([{"ok": 1}, {"ok": 2}, {"ok": 3}])
    f = make(a, b, clock)
    for _ in range(3):
        run(f.generate(settings.model_interpreter, "s", "u", 0.0, SCHEMA))
    assert len(a.calls) == 2                                      # после двух подряд неудач пауза, третий запрос сразу в Groq
    assert f.providers[0].cooldown_until == clock.now + BREAKER_PAUSE_S


def test_both_fail_raises_with_both_names():
    f = make(MockAIClient([AIClientError("x")]), MockAIClient([AIRateLimited("лимит")]))
    with pytest.raises(AIClientError) as e:
        run(f.generate(settings.model_interpreter, "s", "u", 0.0, SCHEMA))
    assert "gemini" in str(e.value) and "groq" in str(e.value)


def test_each_provider_gets_its_own_model_for_the_role():
    a, b = MockAIClient([AIRateLimited("лимит"), AIRateLimited("лимит")]), MockAIClient([{"ok": 1}, {"ok": 2}])
    f = make(a, b)
    current_role.set("narrator")          # роль задаёт вызывающий код: у обеих ролей может быть одна и та же модель Gemini
    run(f.generate(settings.model_narrator, "s", "u", 0.9))
    assert a.calls[0]["model"] == "g-nar" and b.calls[0]["model"] == "q-nar"
    f.providers[0].cooldown_until = 0
    current_role.set("interpreter")
    run(f.generate(settings.model_interpreter, "s", "u", 0.0))
    assert a.calls[1]["model"] == "g-int" and b.calls[1]["model"] == "q-int"
    current_role.set(None)


def test_when_everyone_is_cooling_the_soonest_is_tried():
    clock = Clock()
    a, b = MockAIClient([AIRateLimited("л", 300)]), MockAIClient([AIRateLimited("л", 100), {"ok": "ожил"}])
    f = make(a, b, clock)
    with pytest.raises(AIClientError):
        run(f.generate(settings.model_interpreter, "s", "u", 0.0))
    assert run(f.generate(settings.model_interpreter, "s", "u", 0.0)) == {"ok": "ожил"}      # Groq восстановится раньше
    assert f.last_provider == "groq"


def test_status_reports_counters_and_cooling():
    f = make(MockAIClient([AIRateLimited("лимит", 60)]), MockAIClient([{"ok": 1}]))
    run(f.generate(settings.model_interpreter, "s", "u", 0.0))
    st = {p["provider"]: p for p in f.status()}
    assert st["gemini"]["limited"] == 1 and st["gemini"]["cooling_s"] == 60 and st["groq"]["ok"] == 1 and st["groq"]["active"]


def test_batch_parse_survives_gemini_limit_through_failover():
    valid = {"hero_id": "astrid", "action_type": "investigate", "target_zone": "deck", "intent": "осмотреть палубу",
             "required_stat": "wits", "requires_move_to": "deck"}
    ctx = build_interpreter_context("astrid", ["pier", "deck"], {"deck": ["палуба"]}, [], [], [], [], [],
                                    {"astrid": "pier"}, current_zone="pier")
    f = make(MockAIClient([AIRateLimited("лимит")]), MockAIClient([{"actions": [valid]}]))
    out = run(parse_turn(f, settings.model_interpreter, [{"hero_id": "astrid", "text": "палуба", "context": ctx}]))
    assert out["astrid"]["action_type"] == "investigate" and f.last_provider == "groq"


# --------------------------------------------------------- настройки и сервис
def test_provider_order_follows_keys_and_order_setting():
    assert Settings(_env_file=None, gemini_api_key="g", groq_api_key="q").provider_order == ["gemini", "groq"]
    assert Settings(_env_file=None, gemini_api_key="g", groq_api_key="q", ai_providers="groq,gemini").provider_order == ["groq", "gemini"]
    assert Settings(_env_file=None, groq_api_key="q").provider_order == ["groq"]
    assert Settings(_env_file=None, gemini_api_key="your_key_here").provider_order == []
    assert Settings(_env_file=None, gemini_api_key="g", groq_api_key="q", ai_providers="groq,nope").provider_order == ["groq"]
    assert not Settings(_env_file=None).ai_enabled


def test_service_builds_failover_with_both_providers(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "g")
    monkeypatch.setattr(settings, "groq_api_key", "q")
    monkeypatch.setattr(settings, "ai_providers", "gemini,groq")
    f = service.build_failover()
    assert [p.name for p in f.providers] == ["gemini", "groq"]
    assert f.providers[1].models["interpreter"] == settings.model_groq_interpreter
    monkeypatch.setattr(settings, "groq_api_key", "")
    assert [p.name for p in service.build_failover().providers] == ["gemini"]
    monkeypatch.setattr(settings, "gemini_api_key", "")
    assert service.build_failover() is None


def test_default_groq_models_are_set():
    s = Settings(_env_file=None)
    assert s.model_groq_interpreter and s.model_groq_narrator and s.groq_base_url.startswith("https://api.groq.com")


def test_dev_ai_endpoints_show_each_provider(client):
    f = make(MockAIClient([{"ok": True}]), MockAIClient([AIClientError("нет сети")]))
    service.set_ai_client_for_tests(f)
    ping = client.get("/api/dev/ai-ping").json()
    assert ping["ok"] is True
    by = {p["provider"]: p for p in ping["providers"]}
    assert by["gemini"]["ok"] and not by["groq"]["ok"] and "нет сети" in by["groq"]["error"]
    stats = client.get("/api/dev/ai-stats").json()
    assert {p["provider"] for p in stats["providers"]} == {"gemini", "groq"}


def test_health_lists_providers(client):
    h = client.get("/health").json()
    assert "ai_providers" in h and isinstance(h["ai_providers"], list)
