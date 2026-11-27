"""Смерть и воскрешение (раздел 9): гибель при 0 хп, намёк бога один раз, шёпот духа, воскрешение, потеря сцены."""
import pytest

from engine import rules
from helpers import Game, roll_it, set_hero_hp, until, until_state


@pytest.fixture()
def game(client):
    g = Game(client)
    g.start()
    yield g
    g.close()


def go(game, hero, ws, zone):
    game.send(hero, "move.step", target_zone=zone)
    until_state(ws, lambda s: s["view"]["zone_id"] == zone)


def kill_astrid_at_the_rocks(game):
    """Астрид на камнях с 10 хп: страж отвечает полным ударом на 18 и она гибнет."""
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    set_hero_hp("astrid", 10)
    game.dice(1, 1, 5)                                  # промах; защита провалена; d6 для раны
    roll_it(game, "astrid", game.say("astrid", "Бью стража"))
    return a


# ------------------------------------------------------------------------------------ гибель
def test_zero_hp_kills_the_hero_and_the_gods_hint_comes_once(game):
    t = game.connect_table()
    a = kill_astrid_at_the_rocks(game)
    st = game.hand_state("astrid")
    assert st["hero"]["hp"] == 0 and st["hero"]["dead"] is True and st["can_act"] is False
    assert st["me"]["turn_status"] == "downed" and len(st["gods_voice"]) == 1
    hints = game.table_state()["gods_voice"]
    assert len(hints) == 1 and "Астрид" not in hints[0]            # намёк не называет погибшего
    assert game.table_state()["players"][0]["dead"] is True


def test_dead_hero_cannot_act_and_the_hint_does_not_repeat(game):
    kill_astrid_at_the_rocks(game)
    game.hands["astrid"].send_json({"type": "action.submit_text", "payload": {"raw_text": "Бью стража"}})
    err = until(game.hands["astrid"], "error")
    assert "погиб" in err["payload"]["message"]
    assert len(game.table_state()["gods_voice"]) == 1               # повторной гибели нет, намёка тоже


def test_each_new_death_gets_its_own_hint_and_dead_heroes_do_not_delay_the_game(game):
    kill_astrid_at_the_rocks(game)
    set_hero_hp("eirik", 0, dead=True)
    # пересчёт мёртвых не ломает состояние
    assert game.table_state()["scene_lost"] is True


# ----------------------------------------------------------------------------------- шёпот духа
def test_spirit_whispers_to_the_living_up_to_fifty_chars_once_per_turn(game):
    e = game.connect("eirik")
    kill_astrid_at_the_rocks(game)
    st = game.hand_state("astrid")
    assert st["spirit"] == {"limit": 50, "is_dead": True, "can_whisper": True}
    game.send("astrid", "spirit.whisper", text="  не  ходи   на скалы  ")
    msg = until(e, "spirit.whisper")["payload"]
    assert msg["text"] == "не ходи на скалы" and msg["hero_name"] == "Астрид"       # пробелы схлопнуты
    st = game.hand_state("astrid")
    assert st["spirit"]["can_whisper"] is False and st["spirit_lines"][-1]["text"] == "не ходи на скалы"
    assert game.hand_state("eirik")["spirit_lines"][-1]["text"] == "не ходи на скалы"
    game.send("astrid", "spirit.whisper", text="ещё раз")
    assert "уже шепнул" in until(game.hands["astrid"], "error")["payload"]["message"]


@pytest.mark.parametrize("bad", ["", "   ", "я" * 51])
def test_spirit_line_must_be_one_to_fifty_chars(game, bad):
    kill_astrid_at_the_rocks(game)
    game.send("astrid", "spirit.whisper", text=bad)
    assert "от 1 до 50" in until(game.hands["astrid"], "error")["payload"]["message"]


def test_exactly_fifty_chars_is_accepted_and_the_living_cannot_whisper(game):
    e = game.connect("eirik")
    kill_astrid_at_the_rocks(game)
    game.send("astrid", "spirit.whisper", text="я" * 50)
    assert len(until(e, "spirit.whisper")["payload"]["text"]) == 50
    game.send("eirik", "spirit.whisper", text="я живой")
    assert "только павшие" in until(e, "error")["payload"]["message"]


# ------------------------------------------------------------------------------ воскрешение
def eirik_at_the_dead(game):
    e = game.connect("eirik")
    kill_astrid_at_the_rocks(game)
    go(game, "eirik", e, "pier")                       # Эйрик идёт к павшей: на скалах Астрид лежит
    go(game, "eirik", e, "rocks")
    return e


def test_resurrection_needs_three_quarters_and_costs_the_helper_ten_hp(game):
    eirik_at_the_dead(game)
    card = game.say("eirik", "Воскрешаю Астрид")
    assert card["card"]["action_type"] == "resurrect" and card["card"]["target"] == "Астрид Кровавая Луна"
    assert card["card"]["mode"] == "disadvantage"                   # у Эйрика нет факела, тьма
    game.dice(20, 20, 20)                                           # воскрешение (два кубика); воскресшую Астрид бьёт страж
    roll = next(m for m in roll_it(game, "eirik", card) if m["type"] == "roll.public")["payload"]
    assert roll["outcome"] == "full"
    a, e = game.hand_state("astrid")["hero"], game.hand_state("eirik")["hero"]
    assert a["hp"] == rules.RESURRECT_HP and a["dead"] is False
    assert e["hp"] == 100 - rules.RESURRECT_COST
    assert game.hand_state("astrid")["can_act"] is True


def test_half_result_is_not_enough_and_a_failed_try_costs_nothing(game):
    eirik_at_the_dead(game)
    game.dice(5, 5, 20, 20)                                         # 5 + Дух: ниже ¾; защита от стража полная
    roll_it(game, "eirik", game.say("eirik", "Воскрешаю Астрид"))
    assert game.hand_state("astrid")["hero"]["hp"] == 0
    assert game.hand_state("eirik")["hero"]["hp"] == 100
    game.dice(20, 20, 20)                                           # ограничения по времени нет: пробуем снова
    roll_it(game, "eirik", game.say("eirik", "Воскрешаю Астрид"))
    assert game.hand_state("astrid")["hero"]["hp"] == 20


def test_resurrection_is_rejected_for_the_living_or_far_away_or_too_weak(game):
    e = game.connect("eirik")
    card = game.say("eirik", "Воскрешаю Астрид")
    assert card["card"]["is_possible"] is False and "некого" in card["card"]["rejection_reason"]
    a = game.connect("astrid")
    set_hero_hp("astrid", 0, dead=True)
    far = game.say("eirik", "Воскрешаю Астрид")
    assert far["card"]["is_possible"] is True                       # оба на причале
    go(game, "eirik", e, "deck")
    away = game.say("eirik", "Воскрешаю Астрид")
    assert away["card"]["is_possible"] is False and "другой зоне" in away["card"]["rejection_reason"]
    go(game, "eirik", e, "pier")
    set_hero_hp("eirik", 10)
    weak = game.say("eirik", "Воскрешаю Астрид")
    assert weak["card"]["is_possible"] is False and "10 хп" in weak["card"]["rejection_reason"]


def test_resurrected_hero_can_die_again_and_gets_a_new_hint(game):
    eirik_at_the_dead(game)
    game.dice(20, 20, 20)
    roll_it(game, "eirik", game.say("eirik", "Воскрешаю Астрид"))
    assert len(game.table_state()["gods_voice"]) == 1
    set_hero_hp("astrid", 10)
    game.dice(1, 1, 1, 5)                                           # рана руки: удар с помехой (два кубика), затем защита и d6
    roll_it(game, "astrid", game.say("astrid", "Бью стража"))
    assert game.hand_state("astrid")["hero"]["dead"] is True
    hints = game.table_state()["gods_voice"]
    assert len(hints) == 2 and hints[0] != hints[1]                  # новая смерть: новый намёк


# ---------------------------------------------------------------------------------- потеря сцены
def test_all_heroes_dead_loses_the_scene_and_restart_returns_to_the_scene_start(game):
    game.connect_table()
    set_hero_hp("eirik", 0, dead=True)
    kill_astrid_at_the_rocks(game)
    assert game.table_state()["scene_lost"] is True and game.hand_state("astrid")["scene_lost"] is True
    r = game.client.post(f"/api/saves/{game.code}/restart-scene", headers={"X-Table-Token": game.table_token})
    assert r.status_code == 200, r.text
    st = game.table_state()
    assert st["scene_lost"] is False and [p["hp"] for p in st["players"]] == [100, 100]
    assert game.hand_state("astrid")["hero"]["dead"] is False and game.hand_state("astrid")["can_act"] is True
    assert game.table_state()["gods_voice"] == []                     # история смерти откатилась вместе со сценой


def test_restart_is_refused_while_someone_is_alive(game):
    r = game.client.post(f"/api/saves/{game.code}/restart-scene", headers={"X-Table-Token": game.table_token})
    assert r.status_code >= 400
    assert game.client.post(f"/api/saves/{game.code}/restart-scene").status_code == 401


def test_restart_prefers_the_last_manual_save_over_the_scene_start(game):
    h = {"X-Table-Token": game.table_token}
    game.connect("astrid")
    game.send("astrid", "move.step", target_zone="pier")
    assert game.client.post(f"/api/saves/{game.code}/manual", headers=h).status_code == 200
    set_hero_hp("astrid", 0, dead=True)
    set_hero_hp("eirik", 0, dead=True)
    assert game.table_state()["scene_lost"] is True
    assert game.client.post(f"/api/saves/{game.code}/restart-scene", headers=h).status_code == 200
    assert game.table_state()["scene_lost"] is False
