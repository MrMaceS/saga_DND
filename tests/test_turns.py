"""Общие ходы (раздел 2): ожидание всех, пропуск хоста, уход игрока, фаза защиты, ходовые способности."""
import pytest

from helpers import (Game, enemy_numbers, narration, roll_it, set_hero_hp, skip_others, until, until_state, wait_for)


@pytest.fixture()
def game(client):
    g = Game(client)
    g.start()
    yield g
    g.close()


def go(game, hero, ws, zone):
    game.send(hero, "move.step", target_zone=zone)
    until_state(ws, lambda s: s["view"]["zone_id"] == zone)


def turn(game, hero="astrid"):
    return game.hand_state(hero)["turn"]


def skip(game, hero_id, **kw):
    return game.client.post(f"/api/sessions/{game.code}/skip/{hero_id}", headers={"X-Table-Token": game.table_token}, **kw)


def hurt_guard_at_the_rocks(game, a):
    """Астрид вступает в бой со стражем: он на ногах и будет бить каждый ход."""
    go(game, "astrid", a, "rocks")
    game.dice(20, 20)
    roll_it(game, "astrid", game.say("astrid", "Бью стража"))


# ----------------------------------------------------------------------------------------- ожидание
def test_the_turn_waits_for_everyone_to_declare_before_rolling(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    card = game.say("astrid", "Осматриваю палубу")
    game.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: turn(game)["declared"])
    assert turn(game) == {"no": 1, "phase": "declaring", "declared": True, "waiting_for": ["Эйрик"]}
    assert game.hand_state("astrid")["pending_roll"] is None
    ts = game.table_state()
    assert ts["turn"]["waiting_for"] == ["Эйрик"]
    labels = {p["hero_id"]: p["turn_label"] for p in ts["players"]}
    assert labels == {"astrid": "написал действие", "eirik": "думает"}
    ce = game.say("eirik", "Готовлю похлёбку")
    game.send("eirik", "action.confirm", action_id=ce["action_id"])
    wait_for(lambda: turn(game)["phase"] == "rolling")
    assert {p["hero_id"]: p["turn_label"] for p in game.table_state()["players"]} == {"astrid": "бросает кубик", "eirik": "бросает кубик"}
    assert game.hand_state("astrid")["pending_roll"]["button"] == "БРОСИТЬ 1d20"


def test_new_text_and_confirm_are_refused_once_the_turn_is_rolling(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    card = game.say("astrid", "Осматриваю палубу")
    game.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: turn(game)["declared"])
    skip_others(game, "astrid")
    assert turn(game)["phase"] == "rolling"
    game.send("astrid", "action.submit_text", raw_text="Бью кого-нибудь")
    assert until(a, "error")["payload"]["code"] == "invalid_state"
    assert game.hand_state("astrid")["can_act"] is False


def test_dice_are_rolled_by_the_button_and_outcomes_wait_for_the_last_roll(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(15, 15, 15)
    ca, ce = game.say("astrid", "Осматриваю палубу"), game.say("eirik", "Готовлю похлёбку")
    for hero, c in (("astrid", ca), ("eirik", ce)):
        game.send(hero, "action.confirm", action_id=c["action_id"])
    wait_for(lambda: turn(game)["phase"] == "rolling")
    game.send("astrid", "roll.perform", action_id=ca["action_id"])
    msg = until(e, "dice.rolled")["payload"]                          # кубик Астрид виден всем сразу
    assert msg["hero_id"] == "astrid" and msg["dice"] == [15]
    assert game.hand_state("astrid")["session"]["round_no"] == 1       # исходов нет, пока не бросил Эйрик
    game.send("eirik", "roll.perform", action_id=ce["action_id"])
    narration(a)
    wait_for(lambda: turn(game)["phase"] == "declaring" and turn(game)["no"] == 2)


# ---------------------------------------------------------------------------------------- пропуск хоста
def test_host_skip_lets_the_turn_go_on_and_needs_the_table_token(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(15)
    card = game.say("astrid", "Осматриваю палубу")
    game.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: turn(game)["declared"])
    assert game.client.post(f"/api/sessions/{game.code}/skip/eirik").status_code == 401
    assert skip(game, "nobody").status_code >= 400
    assert skip(game, "eirik").status_code == 200
    assert turn(game)["phase"] == "rolling" and game.table_state()["turn"]["waiting_for"] == ["Астрид"]
    assert any("Эйрик пропускает ход" in f["text"] for f in game.table_state()["feed"])
    game.send("astrid", "roll.perform", action_id=card["action_id"])
    narration(a)
    wait_for(lambda: turn(game)["no"] == 2)
    assert game.hand_state("eirik")["me"]["turn_status"] == "idle"       # в следующем ходу он снова в игре


def test_host_can_skip_a_hero_who_has_not_rolled(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(15)
    ca, ce = game.say("astrid", "Осматриваю палубу"), game.say("eirik", "Готовлю похлёбку")
    for hero, c in (("astrid", ca), ("eirik", ce)):
        game.send(hero, "action.confirm", action_id=c["action_id"])
    wait_for(lambda: turn(game)["phase"] == "rolling")
    game.send("astrid", "roll.perform", action_id=ca["action_id"])
    wait_for(lambda: game.table_state()["turn"]["waiting_for"] == ["Эйрик"])
    assert skip(game, "eirik").status_code == 200                       # молчащий Эйрик не бросает
    narration(a)
    wait_for(lambda: turn(game)["no"] == 2)


def test_a_hero_who_leaves_does_not_hold_the_turn(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(15)
    card = game.say("astrid", "Осматриваю палубу")
    game.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: turn(game)["declared"])
    e.close()                                                            # у Эйрика пропала связь
    wait_for(lambda: turn(game)["phase"] == "rolling", tries=120)
    assert game.table_state()["players"][1]["turn_label"] == "нет связи"


# ---------------------------------------------------------------------------------------- фаза защиты
def test_an_engaged_enemy_strikes_every_turn_and_the_hero_presses_defense(game):
    a, t = game.connect("astrid"), game.connect_table()
    hurt_guard_at_the_rocks(game, a)
    game.dice(20)
    card = game.say("astrid", "Осматриваюсь на камнях")                  # к стражу она даже не повернулась
    roll_it(game, "astrid", card, defend=False)
    pd = game.hand_state("astrid")["pending_defense"]
    assert pd == {"enemy": "Страж тумана", "button": "ЗАЩИТА 1d20", "count": 1}
    assert game.table_state()["turn"]["phase"] == "defending"
    assert {p["hero_id"]: p["turn_label"] for p in game.table_state()["players"]}["astrid"] == "защищается"
    assert turn(game)["no"] == 2 and turn(game)["phase"] == "defending"   # ход ещё не закрыт: идёт защита
    game.dice(5, 2)                                                      # 5 + Сила 4 = 9: ½ защиты; d6 = 2 для раны
    game.send("astrid", "defense.roll")
    res = until(a, "defense.result")["payload"]
    dmg = enemy_numbers("fog_guard")["attack"] // 2
    assert (res["damage"], res["hp"], res["outcome"], res["enemy"]) == (dmg, 100 - dmg, "half", "Страж тумана")
    wait_for(lambda: turn(game)["phase"] == "declaring")


def test_defense_is_refused_when_nobody_attacks(game):
    a = game.connect("astrid")
    game.send("astrid", "defense.roll")
    assert until(a, "error")["payload"]["code"] == "not_found"


def test_server_defends_for_a_skipped_hero_without_bonuses(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    hurt_guard_at_the_rocks(game, a)
    game.dice(20)
    roll_it(game, "astrid", game.say("astrid", "Осматриваюсь на камнях"), defend=False)
    assert game.table_state()["turn"]["phase"] == "defending"
    game.dice(1, 5)                                                      # нат.1: хост пропустил, сервер бросает за неё; d6 для раны
    assert skip(game, "astrid").status_code == 200
    wait_for(lambda: turn(game)["phase"] == "declaring")
    assert game.hand_state("astrid")["hero"]["hp"] == 100 - enemy_numbers("fog_guard")["attack"]   # полный урон, без бонусов


def test_a_dead_hero_is_not_waited_for(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    set_hero_hp("eirik", 0, dead=True)
    game.dice(15)
    card = game.say("astrid", "Осматриваю палубу")
    game.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: turn(game)["phase"] == "rolling")                   # павший Эйрик ход не держит


# ----------------------------------------------------------------------------------- способности и ходы
def test_battle_roar_makes_one_enemy_skip_its_strike_this_turn(game):
    a = game.connect("astrid")
    hurt_guard_at_the_rocks(game, a)
    card = game.say("astrid", "Боевой рёв")
    assert card["card"]["action_type"] == "use_ability" and card["card"]["no_roll"] is True
    game.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: turn(game)["declared"])
    skip_others(game, "astrid")
    wait_for(lambda: turn(game)["no"] == 3)
    assert game.hand_state("astrid")["pending_defense"] is None          # страж промолчал
    assert game.hand_state("astrid")["hero"]["hp"] == 100


def test_unspent_advantage_grants_end_with_the_turn(game):
    g2 = Game(game.client, heroes=("ragnar", "astrid"))
    g2.start()
    r, a = g2.connect("ragnar"), g2.connect("astrid")
    card = g2.say("ragnar", "Применяю Строй клана")
    g2.send("ragnar", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: g2.hand_state("ragnar")["turn"]["declared"])
    skip(g2, "astrid")                                                   # Астрид молчала и не использовала преимущество
    wait_for(lambda: g2.hand_state("ragnar")["turn"]["no"] == 2)
    nxt = g2.say("astrid", "Осматриваю палубу")
    assert nxt["card"]["mode"] is None                                   # выдача ушла вместе с ходом
    g2.close()


def test_fate_rune_rerolls_the_first_failure_of_the_turn(client):
    g = Game(client, heroes=("helga", "astrid"))
    g.start()
    h, a = g.connect("helga"), g.connect("astrid")
    rune = g.say("helga", "Руна судьбы")
    assert rune["card"]["action_type"] == "use_ability" and rune["card"]["ability"]["cost_hp"] == 10
    g.send("helga", "action.confirm", action_id=rune["action_id"])
    wait_for(lambda: g.hand_state("helga")["turn"]["declared"])
    g.dice(2, 18)                                                        # бросок Астрид 2: провал; переброс 18
    card = g.say("astrid", "Осматриваю палубу")
    g.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: g.hand_state("astrid")["turn"]["phase"] == "rolling")
    g.send("astrid", "roll.perform", action_id=card["action_id"])
    msgs = narration(a)
    roll = next(m for m in msgs if m["type"] == "roll.public")["payload"]
    assert roll["natural"] == 18 and roll["outcome"] == "full"          # брошено заново
    assert g.hand_state("helga")["hero"]["hp"] == 90
    assert any("брошен заново" in f["text"] for f in g.table_state()["feed"])
    g.close()


def test_fate_rune_does_nothing_when_nobody_fails(client):
    g = Game(client, heroes=("helga", "astrid"))
    g.start()
    h, a = g.connect("helga"), g.connect("astrid")
    rune = g.say("helga", "Руна судьбы")
    g.send("helga", "action.confirm", action_id=rune["action_id"])
    wait_for(lambda: g.hand_state("helga")["turn"]["declared"])
    g.dice(18)
    card = g.say("astrid", "Осматриваю палубу")
    g.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: g.hand_state("astrid")["turn"]["phase"] == "rolling")
    g.send("astrid", "roll.perform", action_id=card["action_id"])
    msgs = narration(a)
    assert next(m for m in msgs if m["type"] == "roll.public")["payload"]["natural"] == 18
    wait_for(lambda: g.hand_state("astrid")["turn"]["no"] == 2)
    g.dice(2, 18)                                                        # заряд погас вместе с ходом: провал остаётся провалом
    nxt = g.say("astrid", "Осматриваю палубу")
    g.send("astrid", "action.confirm", action_id=nxt["action_id"])
    skip(g, "helga")
    wait_for(lambda: g.hand_state("astrid")["turn"]["phase"] == "rolling")
    g.send("astrid", "roll.perform", action_id=nxt["action_id"])
    roll = next(m for m in narration(a) if m["type"] == "roll.public")["payload"]
    assert roll["natural"] == 2 and roll["outcome"] in ("fail", "critical_fail")
    g.close()
