"""Free-Flow: живой бой, допрос, лечение, импровизация, атомарность шага и параллельность без замка на ИИ."""
import asyncio
import time

import pytest

from app.ai import service
from app.ai.client import AIClientError
from app.services.sync import hero_busy
from app.domain.errors import SagaError
from helpers import Game, act, enemy_numbers, narration, roll_it, set_enemy_hp, until, until_state, until_text, wait_for


@pytest.fixture()
def game(client):
    g = Game(client)
    g.start()
    yield g
    g.close()


def go(game, hero, ws, zone):
    game.send(hero, "move.step", target_zone=zone)
    until_state(ws, lambda s: s["view"]["zone_id"] == zone)


def test_combat_is_live_and_hits_reduce_the_guard(game):
    """Удар: урон = атака (топор 20) × доля. Страж на ногах бьёт в ответ, на 20% хп сдаётся и перестаёт быть целью."""
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    set_enemy_hp("guard_1", 45)
    game.dice(20, 20)                                               # удар: полный; защита: полная, урон 0
    card = game.say("astrid", "Бью стража топором")
    assert card["card"]["action_type"] == "combat" and card["card"]["roll_required"] is True
    assert card["card"]["target_enemy"]["id"] == "guard_1" and card["card"]["difficulty"] is None
    msgs = roll_it(game, "astrid", card)
    roll = next(m for m in msgs if m["type"] == "roll.public")["payload"]
    assert roll["kind"] == "attack" and roll["natural"] == 20 and roll["outcome"] == "full"
    st = game.hand_state("astrid")
    assert st["combat"]["enemy"]["condition"] == "тяжело ранен" and "hp" not in st["combat"]["enemy"]   # числа врага не светятся
    assert st["hero"]["hp"] == 100                                  # защита полная: урона нет
    game.dice(20)                                                   # второй удар: у стража 5 хп из 100, он сдался и не отвечает
    roll_it(game, "astrid", game.say("astrid", "Бью стража ещё раз"))
    nxt = game.say("astrid", "Бью стража ещё раз")                  # сдавшийся не цель: следующий страж
    assert nxt["card"]["target_enemy"]["id"] == "guard_2"


def test_miss_with_counterstrike_hurts_the_hero_and_starts_battle_music(game):
    a, t = game.connect("astrid"), game.connect_table()
    go(game, "astrid", a, "rocks")
    game.dice(1, 1, 5)                                              # натуральная 1; защита: провал; d6 = 5 (рука)
    card = game.say("astrid", "Бью стража")
    roll_it(game, "astrid", card)
    st = game.hand_state("astrid")
    assert st["hero"]["hp"] == 100 - enemy_numbers("fog_guard")["attack"]       # полный урон стража
    assert [w["body_part"] for w in st["hero"]["wounds"]] == ["arm"]    # удар от 15 хп оставляет рану
    assert st["combat"]["active"] is True and st["combat"]["enemy"]["id"] == "guard_1"
    assert game.table_state()["music"]["mode"] == "battle"


def test_injured_hero_is_healed_with_a_roll(game):
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    game.dice(1, 1, 5)
    roll_it(game, "astrid", game.say("astrid", "Бью стража"))
    assert game.hand_state("astrid")["hero"]["wounds"]
    game.dice(20, 20, 20)                                           # перевязка с помехой (два кубика) и защита от стража
    card = game.say("astrid", "Перевязываю свою рану")
    assert card["card"]["action_type"] == "heal" and card["card"]["roll_required"] is True
    roll_it(game, "astrid", card)
    assert game.hand_state("astrid")["hero"]["wounds"] == []        # полный ответ закрывает рану


def test_interrogation_uses_the_manager_and_reveals_only_to_the_interrogator(game):
    a, e = game.connect("astrid"), game.connect("eirik")
    go(game, "astrid", a, "deck")
    go(game, "astrid", a, "hold")
    game.dice(20)
    card = game.say("astrid", "Допрашиваю пленного Тьёдвара")
    assert card["card"]["action_type"] == "interrogate" and card["card"]["target"].startswith("Тьёдвар")
    roll_it(game, "astrid", card)
    texts = [f["text"] for f in game.hand_state("astrid")["facts"]]
    assert any("Ярла держат" in t for t in texts)
    assert not any("Ярла держат" in f["text"] for f in game.hand_state("eirik")["facts"])


def test_nobody_to_interrogate_is_rejected_honestly(game):
    a = game.connect("astrid")
    card = game.say("astrid", "Допрашиваю кого-нибудь")
    assert card["card"]["needs_clarification"] or card["card"]["is_possible"] is False or card["card"]["action_type"] != "interrogate"


def test_free_improvisation_any_idea_gets_a_roll_and_cheap_failure(game):
    """Обычная затея: бросок по шкале, натуральная 1 без серьёзной ставки ничего не ломает (раздел 4)."""
    a = game.connect("astrid")
    game.dice(1)
    card = game.say("astrid", "Пытаюсь приготовить похлёбку из ремня")
    assert card["card"]["action_type"] == "free_improvisation" and card["card"]["roll_required"]
    assert card["card"]["difficulty"] is None and card["card"]["mode"] is None
    roll_it(game, "astrid", card)
    assert game.hand_state("astrid")["hero"]["wounds"] == []


def test_free_improvisation_nat1_hurts_only_with_serious_stakes(game):
    a = game.connect("astrid")
    game.dice(1, 2)                                                         # натуральная 1, часть тела d6 = 2
    card = game.say("astrid", "Безумно прыгаю через пролом одним махом")
    roll_it(game, "astrid", card)
    assert game.hand_state("astrid")["hero"]["wounds"]                      # на кону серьёзное: беда


def test_failed_step_is_rolled_back_completely(game):
    """Если защита упала посреди применения, не остаётся ни ран, ни потери хп; кнопка защиты остаётся."""
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    game.dice(20)                                                  # удар есть, на защиту кубиков не хватит -> сбой шага
    card = game.say("astrid", "Бью стража")
    roll_it(game, "astrid", card, defend=False)
    assert game.hand_state("astrid")["pending_defense"] is not None
    game.send("astrid", "defense.roll")
    assert until(a, "error")["payload"]["code"] == "step_failed"
    st = game.hand_state("astrid")
    assert st["hero"]["wounds"] == [] and st["hero"]["hp"] == 100
    assert st["pending_defense"] is not None                       # защита не засчитана, можно нажать снова
    game.dice(20)
    game.send("astrid", "defense.roll")
    wait_for(lambda: game.hand_state("astrid")["pending_defense"] is None)


class SlowAI:
    """ИИ, который отвечает долго: пока он думает, остальные игроки не должны ждать."""

    def __init__(self, delay):
        self.delay = delay

    async def generate(self, model, system_prompt, user_prompt, temperature, response_schema=None, max_tokens=None):
        await asyncio.sleep(self.delay)
        raise AIClientError("медленный ИИ недоступен")


def test_slow_ai_call_does_not_block_other_players(game):
    """Пока ИИ разбирает заявки хода (долго), остальное идёт: шёпот, окрик, состояние. Замок сессии он не держит."""
    a, e = game.connect("astrid"), game.connect("eirik")
    until(a, "hero.state"); until(e, "hero.state")
    service.set_ai_client_for_tests(SlowAI(1.5))
    ca, ce = game.say("astrid", "Осматриваю палубу"), game.say("eirik", "Готовлю похлёбку")
    game.send("astrid", "action.confirm", action_id=ca["action_id"])
    game.send("eirik", "action.confirm", action_id=ce["action_id"])
    wait_for(lambda: game.hand_state("astrid")["turn"]["phase"] == "parsing", tries=40)
    started = time.monotonic()
    game.send("eirik", "whisper.send", target_hero="astrid", content="тише")
    until_text(e, "Шёпот не долетит")                                  # Астрид уже на палубе: главное, что обработчик ответил сразу
    assert time.monotonic() - started < 1.0, "шёпот ждал ИИ: замок сессии держит сетевой вызов"
    wait_for(lambda: game.hand_state("astrid")["turn"]["phase"] == "rolling", tries=120)   # ИИ отказал: локальный разбор
    assert game.hand_state("astrid")["pending_roll"] is not None





def test_one_active_request_per_hero():
    with hero_busy("s", "astrid"):
        with pytest.raises(SagaError) as err:
            with hero_busy("s", "astrid"):
                pass
        assert err.value.code == "busy"
        with hero_busy("s", "eirik"):                                # другой герой свободен
            pass
    with hero_busy("s", "astrid"):                                  # после выхода герой снова свободен
        pass


def test_two_players_roll_at_the_same_moment_without_conflicts(game):
    """Оба игрока жмут «БРОСИТЬ» почти одновременно: броски не теряются, ход закрывается один раз."""
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(15, 15, 15)
    ca = game.say("astrid", "Готовлю похлёбку")
    ce = game.say("eirik", "Точу топор на камне")
    game.send("astrid", "action.confirm", action_id=ca["action_id"])
    game.send("eirik", "action.confirm", action_id=ce["action_id"])
    wait_for(lambda: game.hand_state("astrid")["turn"]["phase"] == "rolling")
    game.send("astrid", "roll.perform", action_id=ca["action_id"])     # оба жмут кнопку «БРОСИТЬ» почти одновременно
    game.send("eirik", "roll.perform", action_id=ce["action_id"])
    narration(a)
    narration(e)
    wait_for(lambda: game.hand_state("astrid")["turn"]["phase"] == "declaring")
    assert game.hand_state("astrid")["session"]["round_no"] == 2      # один ход на двоих
    assert game.hand_state("astrid")["pending_roll"] is None and game.hand_state("eirik")["pending_roll"] is None


def test_socket_opened_in_the_lobby_before_claiming_a_hero_can_still_act_after_start(client):
    """Регрессия «У вас нет героя»: телефон открывает сокет в лобби, выбирает героя уже на открытом сокете."""
    r = client.post("/api/sessions", json={"name": "Сага", "story_id": "ship_without_crew", "player_count": 2}).json()
    code, table_token = r["join_code"], r["table_token"]
    toks = {n: client.post(f"/api/sessions/{code}/join", json={"player_name": n}).json()["device_token"] for n in ("Анна", "Борис")}
    with client.websocket_connect(f"/ws/hand/{code}?token={toks['Анна']}") as ws, \
            client.websocket_connect(f"/ws/hand/{code}?token={toks['Борис']}"):
        for (name, tok), hero in zip(toks.items(), ("astrid", "eirik")):
            assert client.post(f"/api/sessions/{code}/claim", json={"hero_id": hero, "device_token": tok}).status_code == 200
            assert client.post(f"/api/sessions/{code}/oath", json={"device_token": tok}).status_code == 200
            assert client.post(f"/api/sessions/{code}/ready", json={"device_token": tok, "is_ready": True}).status_code == 200
        assert client.post(f"/api/sessions/{code}/start", headers={"X-Table-Token": table_token}).status_code == 200
        ws.send_json({"type": "action.submit_text", "payload": {"raw_text": "Готовлю похлёбку из ремня"}})
        got = until(ws, "action.recognized")
        assert got["payload"]["card"]["action_type"] == "free_improvisation"
