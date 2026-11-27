"""Видимость и утечки (V-01…V-11). Клиент получает только то, что знает его герой."""
import json

import pytest

from app.ai import service
from app.ai.client import MockAIClient
from helpers import Game, narration, roll_it, until, until_state, wait_for

SECRETS = ("Тьёдвар", "Утопленник", "Сигурд", "оковы Эйрика")


@pytest.fixture()
def game(client):
    g = Game(client)
    g.start()
    yield g
    g.close()


def test_no_secrets_in_any_message_during_a_round(game):
    a, e, t = game.connect("astrid"), game.connect("eirik"), game.connect_table()
    game.dice(15)
    card = game.say("astrid", "Осматриваю палубу")
    seen = {"astrid": roll_it(game, "astrid", card), "eirik": narration(e), "table": narration(t)}
    for who, msgs in seen.items():
        blob = json.dumps(msgs, ensure_ascii=False)
        for secret in SECRETS:
            assert secret not in blob, f"{who} получил «{secret}»"


def test_private_findings_never_reach_other_heroes_or_the_table(game):
    a, e, t = game.connect("astrid"), game.connect("eirik"), game.connect_table()
    game.dice(18)
    card = game.say("astrid", "Осматриваю палубу в поисках ценного")
    roll_it(game, "astrid", card)
    eirik_msgs = narration(e)
    table_msgs = narration(t)
    for msgs in (eirik_msgs, table_msgs):
        blob = json.dumps(msgs, ensure_ascii=False)
        assert "Не открывайте трюм" not in blob and "мешочек" not in blob
    assert "Не открывайте трюм" not in json.dumps(game.hand_state("eirik"), ensure_ascii=False)


def test_table_state_contains_no_personal_data(game):
    ts = game.table_state()
    blob = json.dumps(ts, ensure_ascii=False)
    for forbidden in ("inventory", "facts", "secrets", "device_token", "table_token", "clues"):
        assert forbidden not in blob


def test_token_gives_only_own_hero_state(game):
    a = game.hand_state("astrid")
    e = game.hand_state("eirik")
    assert a["me"]["hero_id"] == "astrid" and e["me"]["hero_id"] == "eirik"
    assert "device_token" not in json.dumps(a) and "table_token" not in json.dumps(a)
    # чужой токен и токен Стола не открывают руку
    assert game.client.get(f"/api/hand/{game.code}", params={"device_token": game.table_token}).status_code == 401
    assert game.client.get(f"/api/table/{game.code}", headers={"X-Table-Token": game.tokens["astrid"]}).status_code == 401


def test_hero_id_in_messages_cannot_be_spoofed(game):
    a = game.connect("astrid")
    game.send("astrid", "action.submit_text", raw_text="Осматриваю палубу", hero_id="eirik")   # герой берётся из токена
    until(a, "action.recognized")
    assert game.hand_state("astrid")["pending_action"] is not None
    assert game.hand_state("eirik")["pending_action"] is None and game.hand_state("eirik")["me"]["turn_status"] == "idle"


def test_heard_by_lists_only_heroes_in_the_same_zone(game):
    a = game.connect("astrid")
    assert [h["hero_id"] for h in game.hand_state("astrid")["heard_by"]] == ["eirik"]
    game.send("astrid", "move.step", target_zone="deck")
    st = until_state(a, lambda s: s["view"]["zone_id"] == "deck")
    assert st["heard_by"] == []


def test_hint_chips_are_built_from_known_things_only(game):
    st = game.hand_state("astrid")
    story = st["chips"]["story"]
    assert story and st["chips"]["simple"]
    for phrase in story:
        for forbidden in ("каюта", "мачта", "Тьёдвар"):
            assert forbidden.lower() not in phrase.lower()
    blob = json.dumps(st["map"], ensure_ascii=False)
    assert "cabin" not in blob and "mast" not in blob


# ----------------------------------------------------------------------- общие запросы к ИИ (шаг 6)
DECK = {"hero_id": "astrid", "action_type": "investigate", "target_zone": "deck", "requires_move_to": "deck",
        "intent": "Осмотреть палубу", "required_stat": "wits"}
COOK = {"hero_id": "eirik", "action_type": "free_improvisation", "intent": "Готовить", "required_stat": "wits"}


def _shared_turn(game, narrate):
    ai = MockAIClient([{"actions": [DECK, COOK]}, narrate])
    service.set_ai_client_for_tests(ai)
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(18, 15, 15)
    cards = {h: game.say(h, t) for h, t in (("astrid", "Осматриваю палубу"), ("eirik", "Готовлю похлёбку"))}
    for h, c in cards.items():
        game.send(h, "action.confirm", action_id=c["action_id"])
    wait_for(lambda: game.hand_state("astrid")["turn"]["phase"] == "rolling", tries=160)
    for h, c in cards.items():
        game.send(h, "roll.perform", action_id=c["action_id"])
    narration(a)
    wait_for(lambda: len(ai.calls) == 2)
    return ai, a, e


def test_request_one_gives_each_hero_only_his_own_context(game):
    ai, a, e = _shared_turn(game, {"public": "Тихо.", "blocks": {}})
    first = json.loads(ai.calls[0]["user_prompt"].split("\n", 1)[1])
    ctx = {p["hero_id"]: json.dumps(p["context"], ensure_ascii=False) for p in first["players"]}
    assert "молот" not in ctx["astrid"] and "топор" not in ctx["eirik"]       # снаряжение чужого героя не уходит
    assert ctx["astrid"] != ctx["eirik"]


def test_request_two_never_mixes_private_finds_between_players_or_leaks_hidden_truth(game):
    ai, a, e = _shared_turn(game, {"public": "Тихо.", "blocks": {}})
    second = json.loads(ai.calls[1]["user_prompt"])
    own = {p["hero_id"]: p["revealed"] for p in second["players"]}
    assert own["eirik"] == [] and any("пергамент" in line for line in own["astrid"])
    for secret in SECRETS:
        assert secret not in json.dumps(ai.calls, ensure_ascii=False)
    assert "hidden" not in json.dumps(second, ensure_ascii=False)


def test_a_hallucinated_secret_in_the_story_cannot_reach_another_hero(game):
    leaky = {"public": "Палуба скрипит.", "blocks": {
        "eirik": "Астрид нашла: под перевёрнутой шлюпкой лежит мешочек, в нём пергамент про трюм."}}
    ai, a, e = _shared_turn(game, leaky)
    wait_for(lambda: game.hand_state("eirik")["turn"]["no"] == 2)
    narration(e)                                                          # рассказ хода дошёл до Эйрика
    assert "пергамент про трюм" not in json.dumps(game.hand_state("eirik"), ensure_ascii=False)
    assert "пергамент про трюм" not in json.dumps(game.table_state(), ensure_ascii=False)


def test_items_found_by_ai_are_private_to_their_owner(client):
    g = Game(client, heroes=("vald", "astrid"))
    g.start()
    narrate = {"public": "Тихо.", "blocks": {}, "items": [
        {"hero_id": "vald", "name": "Серебряная фибула", "kind": "trinket"}]}
    ai = MockAIClient([{"actions": [dict(COOK, hero_id="vald"), DECK]}, narrate])
    service.set_ai_client_for_tests(ai)
    a, v = g.connect("astrid"), g.connect("vald")
    g.dice(15, 15, 15)
    cards = {h: g.say(h, t) for h, t in (("vald", "Готовлю похлёбку"), ("astrid", "Осматриваю палубу"))}
    for h, c in cards.items():
        g.send(h, "action.confirm", action_id=c["action_id"])
    wait_for(lambda: g.hand_state("vald")["turn"]["phase"] == "rolling", tries=160)
    for h, c in cards.items():
        g.send(h, "roll.perform", action_id=c["action_id"])
    wait_for(lambda: "Серебряная фибула" in g.hand_state("vald")["hero"]["inventory"], tries=120)   # рассказ и предметы приходят после хода
    assert "Серебряная фибула" not in json.dumps(g.hand_state("astrid"), ensure_ascii=False)
    assert "Серебряная фибула" not in json.dumps(g.table_state(), ensure_ascii=False)
    g.close()
