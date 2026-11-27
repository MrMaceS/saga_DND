"""Контракт ИИ-слоя (A-01…A-08): схемы, проверка id, повторы, запасной режим, параметры вызова Gemini."""
import json

import pytest

from app.ai.client import AIClientError, GeminiClient, MockAIClient
from app.ai.fallback import narrator_fallback
from app.ai.interpreter import build_interpreter_context, validate_against_context
from app.ai.schemas import InterpreterResponse
from app.ai.turn import narrate_tokens, narrate_turn, parse_tokens, parse_turn
from app.services.turn_ai import assemble, merge_parse

CTX = build_interpreter_context(
    "astrid", ["pier", "deck", "rocks"], {"deck": ["палуба"], "rocks": ["берег"], "pier": ["пирс"]},
    [{"id": "scout_shore", "level": 1, "zone": "rocks", "phrases": {1: "Следить за тенями"}}],
    [], [], ["топор", "факел"], [], {"astrid": "pier", "eirik": "pier"},
    current_zone="pier", zone_names={"pier": "Пирс"})

VALID = {"hero_id": "astrid", "action_type": "investigate", "target_zone": "deck", "intent": "осмотреть палубу",
         "required_stat": "wits", "requires_move_to": "deck"}


def run(coro):
    import asyncio
    return asyncio.run(coro)


CTX_E = build_interpreter_context(
    "eirik", ["pier", "deck", "rocks"], {"deck": ["палуба"], "rocks": ["берег"], "pier": ["пирс"]},
    [], [], [], ["молот"], [], {"astrid": "pier", "eirik": "pier"}, current_zone="pier", zone_names={"pier": "Пирс"})
PLAYERS = [{"hero_id": "astrid", "text": "палуба", "context": CTX}]
BOTH = [*PLAYERS, {"hero_id": "eirik", "text": "тоже палуба", "context": CTX_E}]
VALID_E = dict(VALID, hero_id="eirik")


def batch(*actions):
    return {"actions": list(actions)}


def test_one_request_parses_every_player_and_hero_id_cannot_be_spoofed():
    client = MockAIClient([batch(VALID, VALID_E)])
    out = run(parse_turn(client, "m", BOTH))
    assert set(out) == {"astrid", "eirik"} and out["astrid"]["target_zone"] == "deck"
    assert len(client.calls) == 1                                       # один запрос на весь ход
    body = json.loads(client.calls[0]["user_prompt"].split("\n", 1)[1])
    assert [p["hero_id"] for p in body["players"]] == ["astrid", "eirik"]
    spoof = MockAIClient([batch(dict(VALID, hero_id="ghost"))] * 2)
    assert run(parse_turn(spoof, "m", PLAYERS)) == {}                   # чужого героя в ответе игнорируем


def test_invalid_schema_triggers_one_retry_with_error_feedback():
    client = MockAIClient([{"actions": [{"action_type": "dance"}]}, batch(VALID)])
    out = run(parse_turn(client, "m", PLAYERS))
    assert out["astrid"]["action_type"] == "investigate" and len(client.calls) == 2
    assert "Ошибка" in client.calls[1]["user_prompt"]


def test_each_parse_is_checked_separately_and_only_the_broken_one_is_retried():
    bad = dict(VALID_E, target_zone="cabin", requires_move_to="cabin")
    client = MockAIClient([batch(VALID, bad), batch(VALID_E)])
    out = run(parse_turn(client, "m", BOTH))
    assert set(out) == {"astrid", "eirik"} and len(client.calls) == 2
    assert "cabin" in client.calls[1]["user_prompt"] and out["eirik"]["target_zone"] == "deck"


def test_broken_parse_after_the_retry_is_dropped_so_the_local_one_stays():
    bad = dict(VALID_E, target_zone="cabin", requires_move_to="cabin")
    client = MockAIClient([batch(VALID, bad), batch(VALID, bad)])
    out = run(parse_turn(client, "m", BOTH))
    assert set(out) == {"astrid"}                                       # у Эйрика остаётся локальный разбор


def test_request_tokens_grow_with_the_number_of_players():
    assert parse_tokens(1) < parse_tokens(2) < parse_tokens(4)
    assert narrate_tokens(1) < narrate_tokens(2) < narrate_tokens(4)
    client = MockAIClient([batch(VALID, VALID_E)])
    run(parse_turn(client, "m", BOTH))
    assert client.calls[0]["max_tokens"] == parse_tokens(2)


def test_unknown_hero_and_task_are_rejected():
    assert validate_against_context(dict(VALID, target_hero="nobody"), CTX)
    assert validate_against_context(dict(VALID, target_task="secret_task"), CTX)
    assert validate_against_context(dict(VALID, side_action={"type": "shout", "target_hero": "ghost", "content": "x"}), CTX)
    assert validate_against_context(VALID, CTX) == []


def test_ai_outage_returns_nothing_and_the_game_keeps_the_local_parse():
    client = MockAIClient([AIClientError("down")])
    assert run(parse_turn(client, "m", PLAYERS)) == {}


def test_merge_takes_flags_always_but_type_and_targets_only_for_unrecognised_actions():
    local = {"hero_id": "astrid", "action_type": "investigate", "target_zone": "deck", "intent": "осмотреть",
             "required_stat": "wits", "advantage": False, "disadvantage": False}
    ai = dict(VALID, action_type="combat", target_enemy="guard_1", advantage=True, high_stakes=True)
    merged = merge_parse(local, ai)
    assert merged["action_type"] == "investigate" and merged["advantage"] is True and merged["high_stakes"] is True
    free = dict(local, action_type="free_improvisation")
    assert merge_parse(free, ai)["action_type"] == "combat"             # локально не опознано: берём разбор ИИ
    assert merge_parse(local, dict(ai, hero_id="eirik"))["hero_id"] == "astrid"


def test_needs_roll_false_is_accepted_only_for_safe_free_actions():
    free = {"hero_id": "astrid", "action_type": "free_improvisation", "intent": "x", "required_stat": "wits"}
    plain = dict(VALID, action_type="free_improvisation", needs_roll=False)
    assert merge_parse(free, plain)["auto_success"] is True
    assert merge_parse(free, dict(plain, high_stakes=True))["auto_success"] is False
    assert merge_parse(free, dict(plain, capture=True))["auto_success"] is False
    assert merge_parse(free, dict(VALID, needs_roll=False))["auto_success"] is False       # тип сменился на осмотр
    inv = dict(free, action_type="investigate")
    assert merge_parse(inv, dict(VALID, needs_roll=False))["auto_success"] is False


def test_schema_has_no_numeric_difficulty_and_no_risk_field():
    fields = InterpreterResponse.model_fields
    assert "difficulty" not in fields and "risk" not in fields and "side_action" in fields
    assert "base" not in fields and "difficulty_tags" not in fields             # сложность только преимуществом и помехой
    assert {"advantage", "disadvantage", "edge_reason", "high_stakes", "pure_d20"} <= set(fields)


def outcome(hero, name, revealed=()):
    return {"hero_id": hero, "participants": [hero], "revealed": list(revealed),
            "engine": {"hero_profile": {"id": hero, "name": name}, "action": "действие", "outcome": "half",
                       "effects": [], "revealed": list(revealed), "clock_phrases": []}}


TWO = [outcome("astrid", "Астрид Кровавая Луна", ["В трюме кто-то прячется за бочками"]),
       outcome("eirik", "Эйрик Молот", ["Под доской лежит серебряный гребень с рунами"])]


def test_narration_request_returns_public_blocks_and_items():
    ok = {"public": "Ветер несёт запах соли.", "blocks": {"astrid": "Ты слышишь стук.", "eirik": "Доска скрипит."},
          "items": [{"hero_id": "astrid", "name": "Верёвка", "kind": "tool"}]}
    client = MockAIClient([ok])
    out = run(narrate_turn(client, "m", {"players": [{"hero_id": "astrid"}, {"hero_id": "eirik"}]}))
    assert out["public"] == "Ветер несёт запах соли." and out["blocks"]["eirik"] == "Доска скрипит."
    assert out["items"][0]["name"] == "Верёвка" and client.calls[0]["max_tokens"] == narrate_tokens(2)
    bad = MockAIClient([{"public": 5}, {"public": 6}])
    with pytest.raises(ValueError):
        run(narrate_turn(bad, "m", {"players": []}))


def test_a_spoiled_block_is_replaced_only_for_that_player():
    ai = {"public": "Палуба скрипит под ногами.",
          "blocks": {"astrid": "Бросок кубика удался.",                       # запрещённые слова: заменяется шаблоном
                     "eirik": "Ты нашёл гребень: серебряный гребень с рунами лежит под доской."}}
    out = assemble(TWO, ai)
    assert out["public"] == "Палуба скрипит под ногами."
    assert "кубик" not in out["blocks"]["astrid"].lower() and "В трюме кто-то прячется" in out["blocks"]["astrid"]
    assert out["blocks"]["eirik"] == ai["blocks"]["eirik"]                    # у Эйрика блок чистый и остаётся
    assert [who for who, _ in out["replaced"]] == ["astrid"]


def test_a_block_that_retells_another_heroes_find_is_replaced():
    ai = {"public": "Тихо.", "blocks": {"astrid": "Ты знаешь, что серебряный гребень с рунами лежит под доской.",
                                        "eirik": "Под доской лежит серебряный гребень с рунами, и ты его берёшь."}}
    out = assemble(TWO, ai)
    assert [who for who, _ in out["replaced"]] == ["astrid"]                 # у Эйрика это его собственная находка
    assert "серебряный гребень" not in out["blocks"]["astrid"]


def test_a_public_story_with_a_private_find_is_replaced_by_the_template():
    ai = {"public": "Все слышат: в трюме кто-то прячется за бочками.", "blocks": {}}
    out = assemble(TWO, ai)
    assert "прячется за бочками" not in out["public"] and ("public", "общий рассказ раскрывает личную находку") in out["replaced"]


def test_missing_blocks_and_no_ai_fall_back_to_templates_for_everyone():
    for ai in (None, {"public": "", "blocks": {}}):
        out = assemble(TWO, ai)
        assert out["public"] and set(out["blocks"]) == {"astrid", "eirik"} and all(out["blocks"].values())


def test_fallback_narration_reveals_only_what_the_engine_revealed():
    out = narrator_fallback({"hero_profile": {"id": "astrid", "name": "Астрид Кровавая Луна"},
                             "outcome": "minimal_success", "revealed": ["В трюме кто-то есть"],
                             "clock_phrases": ["Канат натягивается сильнее"]})
    assert "Канат натягивается сильнее" in out["public"]
    assert out["private"] == {"astrid": "Астрид, ты узнаёшь: В трюме кто-то есть."}
    assert "Тьёдвар" not in json.dumps(out, ensure_ascii=False)


def test_gemini_client_passes_json_schema_via_response_json_schema(monkeypatch):
    """Регрессия: raw-схема с $defs раньше уходила в response_schema и ломала вызов."""
    captured = {}

    class FakeModels:
        def generate_content(self, model, contents, config):
            captured.update(model=model, config=config)
            return type("R", (), {"text": json.dumps({"ok": True}), "parsed": None})()

    class FakeClient:
        models = FakeModels()

    client = GeminiClient(api_key="k", timeout_s=5)
    client._client = FakeClient()
    schema = InterpreterResponse.model_json_schema()
    out = run(client.generate("gemini-2.5-flash", "sys", "user", 0.0, schema))
    assert out == {"ok": True}
    cfg = captured["config"]
    assert cfg.response_mime_type == "application/json" and cfg.response_json_schema == schema
    assert cfg.response_schema is None and captured["model"] == "gemini-2.5-flash"


def test_gemini_client_reports_failure_after_retries():
    class Boom:
        class models:
            @staticmethod
            def generate_content(**kw):
                raise RuntimeError("503")

    client = GeminiClient(api_key="k", timeout_s=5, max_retries=2)
    client._client = Boom()
    with pytest.raises(AIClientError):
        run(client.generate("m", "s", "u", 0.0, {"type": "object"}))


def test_default_models_are_not_retired_ones():
    from app.config import Settings
    s = Settings(_env_file=None)
    assert "1.5" not in s.model_interpreter + s.model_narrator and "2.0" not in s.model_interpreter + s.model_narrator
