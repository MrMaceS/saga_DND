"""Способности героев в живой партии: цена в хп, «раз за сцену», выдача преимущества союзникам (раздел 7а)."""
import pytest

from helpers import Game, narration, roll_it, until


@pytest.fixture()
def game(client):
    g = Game(client, heroes=("ragnar", "astrid"))        # оба стартуют на причале, в одной зоне
    g.start()
    yield g
    g.close()


def hp_of(g, hero):
    return g.hand_state(hero)["hero"]["hp"]


def use(g, hero, text_):
    """Заявка про способность: вернуть карточку и, если она принята, подтвердить и дождаться ленты."""
    return g.say(hero, text_)


def test_hand_shows_hp_weapon_and_attack(game):
    h = game.hand_state("astrid")["hero"]
    assert (h["hp"], h["hp_max"], h["weapon"], h["attack"]) == (100, 100, "топор", 20)
    r = game.hand_state("ragnar")["hero"]
    assert (r["weapon"], r["attack"]) == ("меч", 16) and "fate" not in r and "slots" not in r


def test_ability_without_roll_is_the_action_and_gives_allies_advantage(game):
    r = game.connect("ragnar")
    a = game.connect("astrid")
    card = use(game, "ragnar", "Применяю Строй клана")
    assert card["card"]["action_type"] == "use_ability" and card["card"]["no_roll"] is True
    assert card["card"]["ability"]["name"] == "Строй клана"
    game.send("ragnar", "action.confirm", action_id=card["action_id"])
    msg = until(r, "narration.public")
    assert "Строй клана" in msg["payload"]["text"]
    # у Астрид есть факел и темноты нет; преимущество даёт только строй
    ca = game.say("astrid", "Осматриваю палубу")
    assert ca["card"]["mode"] == "advantage" and "Строй клана" in ca["card"]["edge_reasons"]
    game.dice(5, 17)                                                     # два кубика: засчитан лучший
    msgs = roll_it(game, "astrid", ca)
    roll = next(m for m in msgs if m["type"] == "roll.public")["payload"]
    assert roll["mode"] == "advantage" and roll["natural"] == 17
    # выдача потрачена одной проверкой
    again = game.say("astrid", "Осматриваю палубу")
    assert again["card"]["mode"] is None


def test_action_ability_with_cost_takes_hp_and_boosts_the_next_check(game):
    a = game.connect("astrid")
    card = use(game, "astrid", "Ярость! Бью по доскам")
    assert card["card"]["ability"]["cost_hp"] == 10 and card["card"]["mode"] == "advantage"
    assert "Ярость" in card["card"]["edge_reasons"]
    game.dice(5, 7)                                                      # лучший 7, Сила 4: сумма 11 это ¾, ступень выше даёт полный ответ
    msgs = roll_it(game, "astrid", card)
    roll = next(m for m in msgs if m["type"] == "roll.public")["payload"]
    assert roll["natural"] == 7 and roll["total"] == 11 and roll["outcome"] == "full"
    assert hp_of(game, "astrid") == 90                                   # цена в хп


def test_minor_ability_is_once_per_scene(game):
    a = game.connect("astrid")
    first = use(game, "astrid", "Боевой рёв")
    assert first["card"]["is_possible"] is True and first["card"]["no_roll"] is True
    game.send("astrid", "action.confirm", action_id=first["action_id"])
    until(a, "narration.public")
    second = use(game, "astrid", "Боевой рёв")
    assert second["card"]["is_possible"] is False and "уже использована" in second["card"]["rejection_reason"]
    assert game.hand_state("astrid")["hero"]["minor_ready"] is False


def test_one_ally_grant_needs_a_target_and_ragnar_pays_when_the_check_fails(game):
    r = game.connect("ragnar")
    a = game.connect("astrid")
    bad = use(game, "ragnar", "Приказ")
    assert bad["card"]["is_possible"] is False and "союзника" in bad["card"]["rejection_reason"]
    ok = use(game, "ragnar", "Приказ: Астрид, осмотри палубу")
    assert ok["card"]["is_possible"] is True
    game.send("ragnar", "action.confirm", action_id=ok["action_id"])
    until(r, "narration.public")
    ca = game.say("astrid", "Осматриваю палубу")
    assert ca["card"]["mode"] == "advantage"
    game.dice(2, 3)                                                      # лучший 3: 3 + 1 = 4, но это четверть, не провал
    roll_it(game, "astrid", ca)
    assert hp_of(game, "ragnar") == 100                                  # проверка не провалена


def test_ally_grant_failure_costs_the_giver_ten_hp(game):
    r = game.connect("ragnar")
    a = game.connect("astrid")
    ok = use(game, "ragnar", "Приказ: Астрид, осмотри палубу")
    game.send("ragnar", "action.confirm", action_id=ok["action_id"])
    until(r, "narration.public")
    ca = game.say("astrid", "Осматриваю палубу")
    game.dice(1, 1)                                                      # натуральная 1 на обоих кубиках
    roll_it(game, "astrid", ca)
    assert hp_of(game, "ragnar") == 90                                   # «Гордыня»: подвёл приказ

