"""Устойчивость ИИ-слоя: снятая с эксплуатации модель Gemini (404), безнадёжные ошибки и бесшовный офлайн-режим."""
import asyncio
import re
import time
from pathlib import Path

import pytest

from app.ai import service
from app.ai.client import (AIClientError, AIModelUnavailable, AIProviderBusy, AIRateLimited, GeminiClient, MockAIClient,
                           current_role, looks_model_gone, looks_unavailable, suggested_model)
from app.ai.failover import BUSY_PAUSE_S, FailoverClient, MODEL_GONE_PAUSE_S, Provider
from app.config import Settings, settings
from helpers import Game, narration, roll_it

GONE = ("404 NOT_FOUND: This model models/gemini-2.5-flash is no longer available to new users. "
        "Please update your code to use models/gemini-3.8-flash for the latest features and improvements.")
ROOT = Path(__file__).resolve().parent.parent


def run(coro):
    return asyncio.run(coro)


def gemini(handler):
    g = GeminiClient(api_key="x", timeout_s=2, max_retries=2)
    g._get_client = lambda: object()
    calls: list[str] = []

    def fake(client, model, *args):
        calls.append(model)
        return handler(model)
    g._call_sync = fake
    return g, calls


# ------------------------------------------------------------------ модели по умолчанию
def test_default_models_are_current_and_consistent_with_env_example():
    """Не привязываемся к номеру версии: проверяем, что дефолты не из списка снятых и совпадают с .env.example."""
    env = dict(re.findall(r"^([A-Z_]+)=(.*)$", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M))
    defaults = {k: Settings.model_fields[k].default for k in ("model_interpreter", "model_narrator")}
    assert env["MODEL_INTERPRETER"] == defaults["model_interpreter"] and env["MODEL_NARRATOR"] == defaults["model_narrator"]
    retired = ("gemini-1.5", "gemini-2.0", "gemini-2.5-flash", "gemini-2.5-pro")
    for name in defaults.values():
        assert not name.startswith(retired), f"{name} снята с эксплуатации"
    assert defaults["model_interpreter"] == "gemini-3.8-flash"
    groq = {k: Settings.model_fields[k].default for k in ("model_groq_interpreter", "model_groq_narrator")}
    assert set(groq.values()) == {"qwen/qwen3.8-27b"}
    assert env["MODEL_GROQ_INTERPRETER"] == groq["model_groq_interpreter"] and env["MODEL_GROQ_NARRATOR"] == groq["model_groq_narrator"]


def test_google_hint_is_parsed_from_the_404_text():
    assert suggested_model(GONE) == "gemini-3.8-flash"
    assert looks_model_gone(Exception(GONE)) and not looks_model_gone(Exception("503 unavailable"))
    assert suggested_model("обычная ошибка") is None


# --------------------------------------------------------------- самовосстановление Gemini
def test_gemini_404_is_raised_at_once_without_retries_or_model_hopping():
    g, calls = gemini(lambda m: (_ for _ in ()).throw(Exception(GONE)))
    with pytest.raises(AIModelUnavailable) as e:
        run(g.generate("gemini-2.5-flash", "s", "u", 0.0))
    assert calls == ["gemini-2.5-flash"], "404: один вызов, дальше сразу запасной провайдер"
    assert e.value.suggested == "gemini-3.8-flash"


def test_gemini_503_is_not_retried_and_is_reported_as_busy():
    g, calls = gemini(lambda m: (_ for _ in ()).throw(Exception("503 UNAVAILABLE. The model is overloaded.")))
    with pytest.raises(AIProviderBusy):
        run(g.generate("m", "s", "u", 0.0))
    assert len(calls) == 1
    assert looks_unavailable(Exception("503 UNAVAILABLE")) and not looks_unavailable(Exception("400 bad request"))


def test_gemini_timeout_is_not_retried_and_is_fast():
    def slow(model):
        time.sleep(0.4)           # поток дожидается asyncio.run при закрытии цикла, поэтому время меряем внутри
        return {"ok": 1}
    g, calls = gemini(slow)
    g._timeout_s = 0.1

    async def scenario():
        t0 = time.monotonic()
        with pytest.raises(AIProviderBusy):
            await g.generate("m", "s", "u", 0.0)
        return time.monotonic() - t0
    assert run(scenario()) < 0.3 and len(calls) == 1


def test_gemini_does_not_retry_hopeless_errors():
    g, calls = gemini(lambda m: (_ for _ in ()).throw(Exception("403 PERMISSION_DENIED: bad key")))
    with pytest.raises(AIClientError):
        run(g.generate("m", "s", "u", 0.0))
    assert len(calls) == 1


def test_gemini_rate_limit_is_still_reported_as_limit():
    g, _ = gemini(lambda m: (_ for _ in ()).throw(Exception("429 RESOURCE_EXHAUSTED quota")))
    with pytest.raises(AIRateLimited):
        run(g.generate("m", "s", "u", 0.0))


# ------------------------------------------------------------------------ failover
def test_failover_parks_a_provider_whose_model_is_gone_and_serves_from_the_next():
    a = MockAIClient([AIModelUnavailable("модель снята", "new-one")])
    b = MockAIClient([{"ok": 1}, {"ok": 2}])
    f = FailoverClient([Provider("gemini", a, {"interpreter": "g", "narrator": "g"}),
                        Provider("groq", b, {"interpreter": "q", "narrator": "q"})])
    current_role.set("interpreter")
    assert run(f.generate("g", "s", "u", 0.0)) == {"ok": 1}
    assert f.providers[0].cooldown_until >= MODEL_GONE_PAUSE_S - 1 or f.providers[0].cooldown_until > 0
    assert run(f.generate("g", "s", "u", 0.0)) == {"ok": 2}
    assert len(a.calls) == 1, "после 404 первый провайдер на паузе и не получает запросов"
    current_role.set(None)


# -------------------------------------------- игра не зависает без ИИ (по настоящему WebSocket)
@pytest.fixture()
def game(client):
    g = Game(client)
    g.start()
    yield g
    g.close()


class Hang:
    async def generate(self, *a, **k):
        await asyncio.sleep(30)


def test_all_providers_down_falls_back_to_the_offline_interpreter_and_narrator(game):
    service.set_ai_client_for_tests(MockAIClient([AIClientError("Все ИИ-провайдеры недоступны: gemini: 404")] * 8))
    a = game.connect("astrid")
    game.dice(15, 3, 3, 3)
    t0 = time.monotonic()
    card = game.say("astrid", "Готовлю похлёбку из ремня")
    assert card["card"]["action_type"] == "free_improvisation" and card["card"]["roll_required"] is True
    msgs = roll_it(game, "astrid", card)                       # диктор тоже упал: приходит шаблонный текст
    assert any(m["type"] == "narration.public" and m["payload"]["text"] for m in msgs)
    assert time.monotonic() - t0 < 5, "игрок не должен ждать таймаутов упавших провайдеров"


def test_hanging_ai_is_cut_off_by_the_deadline(game, monkeypatch):
    monkeypatch.setattr(settings, "ai_interpret_deadline_s", 0.4)
    monkeypatch.setattr(settings, "ai_narrate_deadline_s", 0.4)
    service.set_ai_client_for_tests(Hang())
    a = game.connect("astrid")
    game.dice(15, 3, 3, 3)
    t0 = time.monotonic()
    card = game.say("astrid", "Готовлю похлёбку из ремня")
    assert card["card"]["roll_required"] is True
    roll_it(game, "astrid", card)
    assert time.monotonic() - t0 < 4


# ----------------------------------- Gemini 503 / зависание: Groq успевает до внешнего срока
class HangClient:
    def __init__(self):
        self.calls = 0

    async def generate(self, *a, **k):
        self.calls += 1
        await asyncio.sleep(30)


def _two(primary, secondary):
    return FailoverClient([Provider("gemini", primary, {"interpreter": "g", "narrator": "g"}),
                           Provider("groq", secondary, {"interpreter": "q", "narrator": "q"})])


def test_failover_switches_to_groq_immediately_on_503():
    a = MockAIClient([AIProviderBusy("503 UNAVAILABLE")])
    b = MockAIClient([{"ok": 1}, {"ok": 2}])
    f = _two(a, b)
    t0 = time.monotonic()
    assert run(f.generate("g", "s", "u", 0.0)) == {"ok": 1}
    assert time.monotonic() - t0 < 0.5
    assert f.providers[0].cooldown_until > 0
    assert run(f.generate("g", "s", "u", 0.0)) == {"ok": 2} and len(a.calls) == 1, "Gemini остывает, к нему не ходим"


def test_hanging_gemini_leaves_time_for_groq_before_the_outer_deadline(monkeypatch):
    monkeypatch.setattr(settings, "ai_attempt_timeout_s", 0.3)
    monkeypatch.setattr(settings, "ai_interpret_deadline_s", 3.0)
    monkeypatch.setattr(settings, "ai_narrate_deadline_s", 3.0)
    hang, groq = HangClient(), MockAIClient([{"ok": "groq"}])
    f = _two(hang, groq)

    async def scenario():
        return await asyncio.wait_for(f.generate("g", "s", "u", 0.0), timeout=settings.ai_interpret_deadline_s)
    t0 = time.monotonic()
    assert run(scenario()) == {"ok": "groq"}
    assert time.monotonic() - t0 < 1.5 and hang.calls == 1 and f.last_provider == "groq"


def test_failover_budget_is_shorter_than_both_outer_deadlines():
    assert settings.ai_failover_budget_s < min(settings.ai_interpret_deadline_s, settings.ai_narrate_deadline_s)
    assert settings.ai_attempt_timeout_s * 2 < settings.ai_failover_budget_s
