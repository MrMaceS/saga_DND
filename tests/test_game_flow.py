"""Игровой поток Free-Flow по WebSocket: заявка -> «Я понял так» -> бросок 1d20 -> результат сразу в мире.

Раундового барьера («Закончить ход») больше нет: каждый игрок действует сам, остальные не ждут.
"""
import json

import pytest
from starlette.websockets import WebSocketDisconnect

from app.ai import service
from app.ai.client import MockAIClient
from app.ws.hub import hub
from helpers import Game, act, collect_until, narration, roll_it, skip_others, until, until_state, until_text, wait_disconnected, wait_for


@pytest.fixture()
def game(client):
    g = Game(client)
    g.start()
    yield g
    g.close()








def test_ws_rejects_bad_tokens(client):
    g = Game(client)
    g.start()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/hand/{g.code}?token=bad"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/table/{g.code}?token=bad"):
            pass
    with pytest.raises(WebSocketDisconnect):          # токен Стола не годится для руки и наоборот
        with client.websocket_connect(f"/ws/hand/{g.code}?token={g.table_token}"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/table/{g.code}?token={g.tokens['astrid']}"):
            pass


def test_connect_pushes_own_state_and_table_state(game):
    a = game.connect("astrid")
    t = game.connect_table()
    st = until(a, "hero.state")["payload"]
    assert st["me"]["hero_id"] == "astrid" and st["hero"]["name"].startswith("Астрид")
    ts = until(t, "table.state")["payload"]
    assert ts["session"]["status"] == "playing" and "facts" not in json.dumps(ts)


def test_turn_end_is_a_noop_and_nobody_waits_for_anyone(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    until(a, "hero.state")
    game.send("astrid", "turn.end")
    st = game.hand_state("astrid")
    assert st["me"]["turn_status"] != "turn_ended" and st["session"]["round_no"] == 1


def test_free_text_search_rolls_server_dice_and_reveals_knowledge(game):
    a, e, t = game.connect("astrid"), game.connect("eirik"), game.connect_table()
    game.dice(15)                                       # d20 = 15
    card = game.say("astrid", "Осматриваю палубу в поисках ценного")
    assert card["card"]["action_type"] == "investigate" and card["card"]["difficulty"] is None
    assert card["card"]["roll_required"] is True and card["card"]["mode"] is None   # у Астрид есть факел: без помехи
    msgs = roll_it(game, "astrid", card)
    roll = next(m for m in msgs if m["type"] == "roll.public")["payload"]
    assert (roll["natural"], roll["total"], roll["dc"], roll["outcome"], roll["share"]) == (15, 16, None, "full", 1.0)
    st = game.hand_state("astrid")
    assert st["session"]["round_no"] == 2
    assert "мешочек с тремя серебряными монетами" in st["hero"]["inventory"]
    assert any("Не открывайте трюм" in c["text"] for c in st["clues"])
    assert st["view"]["zone_id"] == "deck" and st["view"]["zone_name"] == "Палуба"
    other = game.hand_state("eirik")
    assert other["clues"] == [] and len(other["hero"]["inventory"]) == 2
    assert json.dumps(other, ensure_ascii=False).find("Не открывайте трюм") == -1
    assert {z["id"]: z["name"] for z in game.hand_map("eirik")["zones"]}["deck"] is None
    assert {z["id"]: z["name"] for z in game.hand_map("astrid")["zones"]}["deck"] == "Палуба"


def test_roll_button_state_and_no_roll_without_confirmation(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(15)
    card = game.say("astrid", "Осматриваю палубу")
    assert game.hand_state("astrid")["pending_roll"] is None          # пока только черновик
    game.send("astrid", "roll.perform", action_id=card["action_id"])
    assert until(a, "error")["payload"]["code"] == "not_found"
    game.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: game.hand_state("astrid")["turn"]["declared"])
    assert game.hand_state("astrid")["pending_roll"] is None          # кнопка появится, когда объявят все
    assert game.hand_state("astrid")["turn"]["waiting_for"] == ["Эйрик"]
    skip_others(game, "astrid")
    pr = until_state(a, lambda s: s["pending_roll"])["pending_roll"]
    assert pr["button"] == "БРОСИТЬ 1d20" and pr["dc"] is None and pr["mode"] is None


def test_failed_roll_gives_no_information(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(2)                                         # 2+1 = 3 против 12: провал с последствием
    card = game.say("astrid", "Осматриваю палубу")
    roll_it(game, "astrid", card)
    st = game.hand_state("astrid")
    assert st["clues"] == [] and len(st["hero"]["inventory"]) == 2


def test_the_turn_is_shared_and_waits_for_everyone(game):
    """Общий ход: исходы считаются, когда ответили все; оба ходят, потом номер хода растёт на единицу."""
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(15, 15, 15)                                              # у Эйрика темно: два кубика
    ca, ce = game.say("astrid", "Осматриваю палубу"), game.say("eirik", "Готовлю похлёбку")
    game.send("astrid", "action.confirm", action_id=ca["action_id"])
    wait_for(lambda: game.hand_state("astrid")["turn"]["declared"])
    assert game.hand_state("astrid")["turn"] == {"no": 1, "phase": "declaring", "declared": True, "waiting_for": ["Эйрик"]}
    game.send("eirik", "action.confirm", action_id=ce["action_id"])
    wait_for(lambda: game.hand_state("astrid")["turn"]["phase"] == "rolling")
    game.send("astrid", "roll.perform", action_id=ca["action_id"])
    wait_for(lambda: game.hand_state("astrid")["turn"]["waiting_for"] == ["Эйрик"])
    assert game.hand_state("astrid")["session"]["round_no"] == 1        # исходов ещё нет: ждём бросок Эйрика
    game.send("eirik", "roll.perform", action_id=ce["action_id"])
    narration(a)
    wait_for(lambda: game.hand_state("astrid")["turn"]["phase"] == "declaring")
    assert game.hand_state("eirik")["session"]["round_no"] == 2


def test_clocks_tick_once_per_turn_and_trigger_cutscenes(game):
    a, e, t = game.connect("astrid"), game.connect("eirik"), game.connect_table()
    for _ in range(3):                                    # три хода: часы теней на три деления
        act(game, "astrid", "Готовлю похлёбку")
    seen = []
    for _ in range(250):
        m = t.receive_json()
        seen.append(m)
        if m["type"] == "cutscene.play" and m["payload"]["id"] == "cs_shadows_pier":
            break
    assert any(m["type"] == "cutscene.play" for m in seen)
    for _ in range(4):
        act(game, "astrid", "Готовлю похлёбку")
    clocks = {c["id"]: c for c in game.table_map()["clocks"]}
    assert clocks["third_strike"]["stage"] == "near_doom" and clocks["third_strike"]["filled"] is None


def test_understanding_a_threat_stops_its_clock(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(18)                                       # 18+1 = 19 против 12: успех, уровень 2
    card = game.say("astrid", "Проверю канат")
    assert card["card"]["action_type"] == "investigate"
    roll_it(game, "astrid", card)
    anchor = {c["id"]: c for c in game.table_map()["clocks"]}["anchor"]
    assert anchor["named"] is True and (anchor["filled"], anchor["segments"]) == (0, 4)
    for _ in range(3):
        act(game, "astrid", "Готовлю похлёбку")
    assert {c["id"]: c for c in game.table_map()["clocks"]}["anchor"]["filled"] == 0


def test_whisper_only_in_same_zone_and_shout_needs_a_roll(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    until(a, "hero.state"); until(e, "hero.state")
    game.send("astrid", "whisper.send", target_hero="eirik", content="тише")
    assert until(e, "feed.message")["payload"]["kind"] == "whisper"
    game.send("astrid", "move.step", target_zone="deck")
    until_state(a, lambda s: s["view"]["zone_id"] == "deck")
    game.send("astrid", "whisper.send", target_hero="eirik", content="слышишь?")
    until_text(a, "не долетит")
    game.dice(10, 4)                                     # ночью окрик с помехой: два кубика, засчитан худший (4)
    game.send("astrid", "shout.send", target_hero="eirik", content="Эйрик, сюда!")
    roll = until(a, "roll.public")["payload"]
    assert roll["mode"] == "disadvantage" and roll["dice"] == [10, 4] and roll["natural"] == 4
    assert roll["total"] == 6 and roll["dc"] is None and roll["outcome"] == "quarter"   # 4 + Дух 2
    assert until(e, "feed.message")["payload"]["kind"] == "shout"
    game.send("astrid", "shout.send", target_hero="eirik", content="ещё раз")
    until_text(a, "один раз за раунд")


def test_joint_action_needs_consent_and_shares_one_roll(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    card = game.say("astrid", "Зову Эйрика осмотреть палубу")
    assert [c["hero_id"] for c in card["card"]["consent_from"]] == ["eirik"]
    game.send("astrid", "action.confirm", action_id=card["action_id"])
    req = until_state(e, lambda s: s["consent_requests"])["consent_requests"]
    assert len(req) == 1 and req[0]["from_hero"] == "astrid"
    assert game.hand_state("astrid")["consent_requests"] == []        # просьба видна только адресату
    game.send("astrid", "roll.perform", action_id=card["action_id"])   # пока соратник не ответил, бросать нельзя
    assert until(a, "error")["payload"]["code"] == "not_found"
    game.send("eirik", "consent.respond", action_id=req[0]["action_id"], accept=True)
    until_state(e, lambda s: s["me"]["turn_status"] in ("in_group_action", "turn_ended"))
    wait_for(lambda: game.hand_state("astrid")["turn"]["phase"] == "rolling")
    game.dice(18)
    game.send("astrid", "roll.perform", action_id=card["action_id"])
    narration(a)
    assert any("Не открывайте трюм" in c["text"] for c in game.hand_state("eirik")["clues"])   # знание общее
    assert game.hand_state("eirik")["me"]["turn_status"] == "idle"


def test_declined_consent_leaves_hero_alone(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    card = game.say("astrid", "Прошу Эйрика пойти со мной осмотреть палубу")
    game.send("astrid", "action.confirm", action_id=card["action_id"])
    req = until_state(e, lambda s: s["consent_requests"])["consent_requests"]
    game.send("eirik", "consent.respond", action_id=req[0]["action_id"], accept=False)
    until_state(e, lambda s: not s["consent_requests"])
    skip_others(game, "astrid")                                         # Эйрик отказался и молчит: хост пропускает его
    wait_for(lambda: game.hand_state("astrid")["turn"]["phase"] == "rolling")
    game.dice(18)
    game.send("astrid", "roll.perform", action_id=card["action_id"])
    narration(a)
    assert game.hand_state("eirik")["clues"] == []


def test_disconnected_player_does_not_block_anyone(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    until(a, "hero.state")
    e.close()
    wait_disconnected(game, "eirik")
    act(game, "astrid", "Готовлю похлёбку")
    assert game.hand_state("astrid")["session"]["round_no"] == 2


def test_combat_without_an_enemy_becomes_a_free_improvisation(game):
    """Заглушки «не с кем драться» больше нет: затея «Да, и…» с проверкой."""
    a = game.connect("astrid")
    card = game.say("astrid", "Бью топором по бочке")
    assert card["card"]["is_possible"] is True and card["card"]["roll_required"] is True
    assert card["card"]["action_type"] == "free_improvisation"


def test_move_step_rules(game):
    a = game.connect("astrid")
    game.send("astrid", "move.step", target_zone="hold")            # трюм не соседний с пирсом
    assert until(a, "error")["payload"]["code"] == "action_unavailable"
    game.send("astrid", "move.step", target_zone="rocks")           # берег: Free-Flow, перешёл сразу
    until_state(a, lambda s: s["view"]["zone_id"] == "rocks")


def test_ai_is_asked_twice_per_turn_for_all_players_together(game):
    parse = {"actions": [
        {"hero_id": "astrid", "action_type": "investigate", "target_zone": "deck", "intent": "Осмотреть палубу",
         "required_stat": "wits", "requires_move_to": "deck"},
        {"hero_id": "eirik", "action_type": "free_improvisation", "intent": "Готовить похлёбку", "required_stat": "wits"}]}
    narrate = {"public": "Астрид и Эйрик возятся на палубе.",
               "blocks": {"astrid": "Под шлюпкой что-то блеснуло.", "eirik": "Похлёбка вышла жидкой."}}
    ai = MockAIClient([parse, narrate])
    service.set_ai_client_for_tests(ai)
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(15, 15, 15)
    ca, ce = game.say("astrid", "Осматриваю палубу"), game.say("eirik", "Готовлю похлёбку")
    for hero, c in (("astrid", ca), ("eirik", ce)):
        game.send(hero, "action.confirm", action_id=c["action_id"])
    wait_for(lambda: game.hand_state("astrid")["turn"]["phase"] == "rolling", tries=160)
    game.send("astrid", "roll.perform", action_id=ca["action_id"])
    game.send("eirik", "roll.perform", action_id=ce["action_id"])
    msgs = narration(a)
    assert "Астрид и Эйрик возятся на палубе." in [m["payload"]["text"] for m in msgs if m["type"] == "narration.public"]
    until_text(a, "Под шлюпкой что-то блеснуло.")
    until_text(e, "Похлёбка вышла жидкой.")
    assert len(ai.calls) == 2                                           # два общих запроса на весь ход, а не по одному на игрока
    first = json.loads(ai.calls[0]["user_prompt"].split("\n", 1)[1])
    second = json.loads(ai.calls[1]["user_prompt"])
    assert [p["hero_id"] for p in first["players"]] == ["astrid", "eirik"]
    assert [p["hero_id"] for p in second["players"]] == ["astrid", "eirik"]
    assert ai.calls[0]["max_tokens"] < ai.calls[1]["max_tokens"] * 2 and ai.calls[0]["max_tokens"] >= 260



def test_unclear_text_asks_a_question_and_cannot_be_confirmed(game):
    a = game.connect("astrid")
    card = game.say("astrid", "хм")
    assert card["card"]["needs_clarification"] is True and card["card"]["clarifying_question"]
    game.send("astrid", "action.confirm", action_id=card["action_id"])
    assert until(a, "error")["payload"]["code"] == "action_unavailable"


def test_unknown_zone_names_do_not_exist_for_the_hero(game):
    a = game.connect("astrid")
    card = game.say("astrid", "Иду в каюту")
    assert card["card"]["needs_clarification"] is True              # каюты герой не знает: она не раскрывается


def test_settings_votes_follow_rules(game):
    # настройки меняются только в лобби
    other = Game(game.client)
    a, e = other.connect("astrid"), other.connect("eirik")
    other.send("astrid", "setting.propose", key="cruelty", value="bloody")
    vote = until_state(e, lambda s: s["votes"])["votes"][0]
    assert vote["rule"] == "unanimous" and other.hand_state("astrid")["session"]["settings"]["cruelty"] == "restrained"
    other.send("eirik", "setting.vote", vote_id=vote["id"], agree=True)
    until_state(a, lambda s: s["session"]["settings"]["cruelty"] == "bloody")
    other.close()


def test_game_starts_with_the_prologue_then_the_ship_scene(client):
    """Регрессия: «intro» нигде не обрабатывался, и сага начиналась не с пролога."""
    g = Game(client)
    g.swear_and_ready()
    t = g.connect_table()
    until(t, "table.state")
    assert g.start().status_code == 200
    first = until(t, "cutscene.play")["payload"]["id"]
    second = until(t, "cutscene.play")["payload"]["id"]
    assert (first, second) == ("cs_prologue", "cs_ship_arrives")
    g.close()
