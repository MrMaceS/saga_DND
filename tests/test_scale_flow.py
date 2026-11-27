"""Шкала, преимущество и помеха в живой партии: сервер сам бросает второй кубик и открывает знание по доле."""
import pytest

from helpers import Game, narration, roll_it, until_state


@pytest.fixture()
def game(client):
    g = Game(client)
    g.start()
    yield g
    g.close()


def roll_msg(msgs):
    return next(m for m in msgs if m["type"] == "roll.public")["payload"]


def test_darkness_without_torch_gives_disadvantage_and_server_rolls_two_dice(game):
    e = game.connect("eirik")                       # у Эйрика нет факела, ночь
    game.dice(18, 5)
    card = game.say("eirik", "Осматриваю палубу")
    assert card["card"]["mode"] == "disadvantage" and "темнота" in card["card"]["edge_reasons"]
    roll = roll_msg(roll_it(game, "eirik", card))
    assert roll["dice"] == [18, 5] and roll["natural"] == 5 and roll["mode"] == "disadvantage"
    assert roll["dc"] is None and roll["outcome"] in {"quarter", "half", "three_quarters", "fail"}


def test_prepared_advantage_cancels_darkness(game):
    e = game.connect("eirik")
    game.dice(9)                                    # погасли: остался один кубик
    card = game.say("eirik", "Тихо осматриваю палубу")     # осторожность даёт преимущество, темнота помеху
    assert card["card"]["mode"] is None
    roll = roll_msg(roll_it(game, "eirik", card))
    assert roll["dice"] == [9] and roll["mode"] is None


def test_partial_result_gives_partial_finds(game):
    a = game.connect("astrid")
    game.dice(6)                                    # 6 + Разум 1 = 7: половина ответа
    card = game.say("astrid", "Осматриваю палубу в поисках ценного")
    roll = roll_msg(roll_it(game, "astrid", card))
    assert roll["outcome"] == "half" and roll["share"] == 0.5
    st = game.hand_state("astrid")
    assert "мешочек с тремя серебряными монетами" in st["hero"]["inventory"]   # находка половины ответа
    assert not any("Не открывайте трюм" in c["text"] for c in st["clues"])    # пергамент только при полном ответе


def test_natural_one_on_ordinary_search_is_a_cheap_failure(game):
    a = game.connect("astrid")
    game.dice(1)
    card = game.say("astrid", "Осматриваю палубу в поисках ценного")
    roll = roll_msg(roll_it(game, "astrid", card))
    assert roll["outcome"] == "critical_fail" and roll["share"] == 0.0
    st = game.hand_state("astrid")
    assert st["clues"] == [] and len(st["hero"]["inventory"]) == 2
