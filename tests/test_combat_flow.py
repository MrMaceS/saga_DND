"""Бой по хп в живой партии: урон по шкале, ответный удар, раны и помехи, сдача врага, «Пленить»."""
import pytest

from app.services import actions
from helpers import Game, enemy_numbers, roll_it, set_enemy_hp, until_state


@pytest.fixture()
def game(client):
    g = Game(client)
    g.start()
    yield g
    g.close()


def go(game, hero, ws, zone):
    game.send(hero, "move.step", target_zone=zone)
    until_state(ws, lambda s: s["view"]["zone_id"] == zone)


def roll_of(msgs):
    return next(m for m in msgs if m["type"] == "roll.public")["payload"]


def test_damage_scales_with_the_share_of_the_result(game):
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    game.dice(5, 20)                                   # удар: 5 + Сила 4 = 9 это ½ (урон 10); защита полная
    roll = roll_of(roll_it(game, "astrid", game.say("astrid", "Бью стража")))
    assert roll["total"] == 9 and roll["outcome"] == "half"
    assert game.hand_state("astrid")["combat"]["enemy"]["condition"] == "цел"          # 40 из 50 хп


def test_defense_share_scales_the_damage_taken(game):
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    game.dice(20, 5, 2)                                # защита: 5 + Сила 4 = 9 это ½; d6 = 2 для раны
    roll_it(game, "astrid", game.say("astrid", "Бью стража"))
    hit = enemy_numbers("fog_guard")["attack"] // 2     # урон по ½ защиты
    st = game.hand_state("astrid")["hero"]
    assert st["hp"] == 100 - hit and len(st["wounds"]) == 1     # от порога удар оставляет рану


def test_rage_costs_hp_and_doubles_damage(game):
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    game.dice(5, 20, 20)                               # Ярость: преимущество, лучший кубик 20: полный; урон 20 × 2 = 40; защита полная
    card = game.say("astrid", "Ярость! Бью стража")
    assert card["card"]["ability"]["name"] == "Ярость" and card["card"]["mode"] == "advantage"
    roll_it(game, "astrid", card)
    assert game.hand_state("astrid")["hero"]["hp"] == 90                               # цена Ярости
    assert game.hand_state("astrid")["combat"]["enemy"]["hp_pct"] == 100 - 2 * 20     # без Ярости было бы 80


def test_surrendered_guard_can_be_interrogated(game):
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    set_enemy_hp("guard_1", 25)                        # 20 урона оставят 5 из 100: враг сдаётся
    game.dice(20, 20)
    roll_it(game, "astrid", game.say("astrid", "Бью стража"))
    nxt = game.say("astrid", "Бью стража ещё раз")                                     # сдавшийся не цель: следующий страж
    assert nxt["card"]["target_enemy"]["id"] == "guard_2"
    card = game.say("astrid", "Допрашиваю стража: что вы охраняете?")
    assert card["card"]["action_type"] == "interrogate" and card["card"]["target"] == "Страж тумана"


def test_capture_is_the_same_attack_that_keeps_the_enemy_alive(game):
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    card = game.say("astrid", "Пленяю стража")
    assert card["card"]["action_type"] == "combat" and card["card"]["capture"] is True
    assert game.say("astrid", "Бью стража")["card"]["capture"] is False


def test_arm_wound_gives_disadvantage_on_attacks_only(game):
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    game.dice(1, 1, 5)                                 # нат.1, защита провалена: 18 урона, d6 = 5 (рука)
    roll_it(game, "astrid", game.say("astrid", "Бью стража"))
    hit = game.say("astrid", "Бью стража ещё раз")
    assert hit["card"]["mode"] == "disadvantage" and "рана руки" in hit["card"]["edge_reasons"]
    search = game.say("astrid", "Осматриваюсь на камнях")
    assert "рана руки" not in search["card"]["edge_reasons"]


def test_bandaging_stops_bleeding_text_is_in_the_card(game):
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    game.dice(1, 1, 5)
    roll_it(game, "astrid", game.say("astrid", "Бью стража"))
    card = game.say("astrid", "Перевязываю свою рану")
    assert card["card"]["action_type"] == "heal" and card["card"]["difficulty"] is None


# ------------------------------------------------------------------------------ броня и щит
def hs(inventory, wounds=()):
    return {"abilities": {"used": [], "self": {}, "grants": []}, "inventory": inventory, "wounds": list(wounds)}


def test_heavy_armor_gives_disadvantage_on_every_action():
    adv, dis, why = actions.world_edge({"light": "torch", "time": "day"}, ["кольчуга", "меч"], False, False)
    assert dis and "тяжёлая броня" in why
    assert not actions.world_edge({"light": "torch", "time": "day"}, ["меч"], False, False)[1]


def test_shield_gives_halldora_advantage_on_defense_only():
    adv, dis, why = actions.ability_extra("halldora", hs(["копьё", "щит"]), "defense")
    assert adv and "щит" in why
    assert not actions.ability_extra("halldora", hs(["копьё"]), "defense")[0]
    assert not actions.ability_extra("halldora", hs(["копьё", "щит"]), "combat")[0]
