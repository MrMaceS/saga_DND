"""Шаг 6: два общих запроса ИИ за ход, очередь с лимитом, блоки по игрокам, предметы от ИИ, допрос с рычагом."""
import json

import pytest

from app.ai import service
from app.ai.client import MockAIClient
from app.ai.queue import AIQueue
from app.config import settings
from app.engine import interrogation as intr
from app.engine import items as item_rules
from helpers import Game, narration, set_hero_hp, skip_others, until, until_text, wait_for

DECK = {"hero_id": "astrid", "action_type": "investigate", "target_zone": "deck", "requires_move_to": "deck",
        "intent": "Осмотреть палубу", "required_stat": "wits"}
COOK = {"hero_id": "eirik", "action_type": "free_improvisation", "intent": "Готовить похлёбку", "required_stat": "wits"}


def phase(g, hero="astrid"):
    return g.hand_state(hero)["turn"]["phase"]


def both_declare(g, parse_actions, texts=("Осматриваю палубу", "Готовлю похлёбку"), heroes=("astrid", "eirik")):
    cards = {h: g.say(h, t) for h, t in zip(heroes, texts)}
    for h, c in cards.items():
        g.send(h, "action.confirm", action_id=c["action_id"])
    wait_for(lambda: phase(g, heroes[0]) == "rolling", tries=160)
    return cards


# ============================================================================== очередь с лимитом
def test_queue_allows_the_limit_per_minute_per_session_and_frees_slots_after_a_minute():
    t = [0.0]
    q = AIQueue(clock=lambda: t[0])
    old = settings.ai_requests_per_minute
    settings.ai_requests_per_minute = 3
    try:
        assert [q.try_take("s1") for _ in range(4)] == [True, True, True, False]
        assert q.try_take("s2") is True                                   # у другой сессии свой счёт
        assert q.remaining("s1") == 0
        t[0] = 59.9
        assert q.try_take("s1") is False
        t[0] = 60.1
        assert q.remaining("s1") == 3 and q.try_take("s1") is True
    finally:
        settings.ai_requests_per_minute = old


def test_default_limit_is_fifteen_requests_per_minute():
    assert settings.ai_requests_per_minute == 15 and settings.ai_items_per_scene == 3


@pytest.mark.asyncio
async def test_queue_serialises_requests_of_one_session():
    import asyncio
    q = AIQueue()
    order = []

    async def job(n):
        order.append(f"in{n}")
        await asyncio.sleep(0.02)
        order.append(f"out{n}")
    await asyncio.gather(q.run("s", lambda: job(1)), q.run("s", lambda: job(2)))
    assert order == ["in1", "out1", "in2", "out2"]                        # по одному запросу сессии за раз


# ================================================================================ два запроса в партии
@pytest.fixture()
def game(client):
    g = Game(client)
    g.start()
    yield g
    g.close()


def test_when_the_rate_limit_is_spent_the_story_comes_from_templates(game):
    old = settings.ai_requests_per_minute
    settings.ai_requests_per_minute = 1                                    # хватает только на разбор заявок
    try:
        ai = MockAIClient([{"actions": [DECK, COOK]}, {"public": "ИИ-рассказ, которого не будет", "blocks": {}}])
        service.set_ai_client_for_tests(ai)
        a, e = game.connect("astrid"), game.connect("eirik")
        game.dice(15, 15, 15)
        cards = both_declare(game, None)
        for h, c in cards.items():
            game.send(h, "roll.perform", action_id=c["action_id"])
        msgs = narration(a)
        text = next(m for m in msgs if m["type"] == "narration.public")["payload"]["text"]
        assert "ИИ-рассказ" not in text and text                           # шаблон, игра не остановилась
        assert len(ai.calls) == 1
    finally:
        settings.ai_requests_per_minute = old


def test_ai_parse_adds_advantage_and_the_card_and_dice_follow(game):
    ai = MockAIClient([{"actions": [dict(DECK, advantage=True, edge_reason="знает палубу"), COOK]},
                       {"public": "Тихо.", "blocks": {}}])
    service.set_ai_client_for_tests(ai)
    a, e = game.connect("astrid"), game.connect("eirik")
    cards = both_declare(game, None)
    pr = game.hand_state("astrid")["pending_roll"]
    assert pr["mode"] == "advantage"                                       # локально у Астрид режима не было
    game.dice(5, 17, 10, 10)
    game.send("astrid", "roll.perform", action_id=cards["astrid"]["action_id"])
    msg = until(e, "dice.rolled")["payload"]
    assert msg["dice"] == [5, 17] and msg["mode"] == "advantage"           # второй кубик бросил сервер


def test_ai_may_call_a_trivial_free_action_roll_free_but_not_a_risky_one(game):
    ai = MockAIClient([{"actions": [DECK, dict(COOK, needs_roll=False)]}, {"public": "Тихо.", "blocks": {}}])
    service.set_ai_client_for_tests(ai)
    a, e = game.connect("astrid"), game.connect("eirik")
    cards = both_declare(game, None)
    assert game.hand_state("eirik")["pending_roll"] is None               # Эйрик без броска
    assert game.table_state()["turn"]["waiting_for"] == ["Астрид"]
    game.dice(15)
    game.send("astrid", "roll.perform", action_id=cards["astrid"]["action_id"])
    msgs = narration(a)
    wait_for(lambda: game.hand_state("astrid")["turn"]["no"] == 2)
    assert not any(m["type"] == "roll.public" and m["payload"]["hero_id"] == "eirik" for m in msgs)


def test_a_block_that_retells_another_heroes_find_is_replaced_only_for_that_hero(game):
    leaky = {"public": "Палуба скрипит.",
             "blocks": {"astrid": "Ты что-то нашла под шлюпкой.",
                        "eirik": "Под перевёрнутой шлюпкой лежит мешочек, а в нём пергамент про трюм."}}
    service.set_ai_client_for_tests(MockAIClient([{"actions": [DECK, COOK]}, leaky]))
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(18, 15, 15)
    cards = both_declare(game, None)
    for h, c in cards.items():
        game.send(h, "roll.perform", action_id=c["action_id"])
    until_text(a, "Ты что-то нашла под шлюпкой.")                          # блок Астрид цел
    blob = json.dumps(game.table_state(), ensure_ascii=False)
    assert "пергамент про трюм" not in blob
    feed = []
    wait_for(lambda: game.hand_state("eirik")["turn"]["no"] == 2)
    for _ in range(80):
        try:
            m = e.receive_json()
        except Exception:
            break
        feed.append(m)
        if m["type"] == "hero.state" and m["payload"]["turn"]["no"] == 2:
            break
    assert "пергамент про трюм" not in json.dumps(feed, ensure_ascii=False)      # Эйрик пересказ чужой находки не получил


def test_the_shared_request_carries_each_players_own_finds_and_no_hidden_truth(game):
    ai = MockAIClient([{"actions": [DECK, COOK]}, {"public": "Тихо.", "blocks": {}}])
    service.set_ai_client_for_tests(ai)
    a, e = game.connect("astrid"), game.connect("eirik")
    game.dice(18, 15, 15)
    cards = both_declare(game, None)
    for h, c in cards.items():
        game.send(h, "roll.perform", action_id=c["action_id"])
    narration(a)
    wait_for(lambda: len(ai.calls) == 2)
    second = json.loads(ai.calls[1]["user_prompt"])
    by_hero = {p["hero_id"]: p for p in second["players"]}
    assert any("пергамент" in line for line in by_hero["astrid"]["revealed"])
    assert by_hero["eirik"]["revealed"] == []                             # чужая находка не попала в блок Эйрика
    blob = json.dumps(ai.calls, ensure_ascii=False)
    for secret in ("Тьёдвар", "Утопленник", "Сигурд", "оковы Эйрика"):
        assert secret not in blob                                         # скрытая правда в ИИ не уходит
    first = json.loads(ai.calls[0]["user_prompt"].split("\n", 1)[1])
    for p in first["players"]:
        assert "Тьёдвар" not in json.dumps(p["context"], ensure_ascii=False)


# ================================================================================== предметы от ИИ
def test_item_validation_rules():
    ok = dict(inventory=[], hidden_texts=[], banned_words=["бросок"], hero_ids=["vald", "astrid"])
    item, why = item_rules.validate_item({"hero_id": "vald", "name": "Ржавый тесак", "kind": "weapon", "attack": 12}, **ok)
    assert why is None and item["attack"] == 12
    bad = [
        ({"name": "Меч богов", "kind": "weapon", "attack": 40}, "атака"),                      # убил бы с одного удара
        ({"name": "Тесак", "kind": "weapon"}, "атака"),
        ({"name": "Яд мгновенной смерти", "kind": "trinket"}, "убивает"),
        ({"name": "Отвар", "kind": "medicine", "heal_hp": 20}, "побочный"),                    # лекарство всегда с побочкой
        ({"name": "Отвар", "kind": "medicine", "heal_hp": 99, "side_effect": "тошнит"}, "от 10 до 30"),
        ({"name": "Отвар", "kind": "medicine", "heal_hp": 5, "side_effect": "тошнит"}, "от 10 до 30"),
        ({"name": "Статуэтка", "kind": "relic"}, "тип"),
        ({"name": "Х", "kind": "tool"}, "название"),
        ({"name": "Бросок-копьё", "kind": "tool"}, "запрещённые"),
        ({"name": "Что угодно", "kind": "tool", "hero_id": "ghost"}, "герой"),
    ]
    for proposal, part in bad:
        item, why = item_rules.validate_item({"hero_id": "vald", **proposal}, **ok)
        assert item is None and part in why, (proposal, why)
    assert item_rules.validate_item({"hero_id": "vald", "name": "Тесак", "kind": "weapon", "attack": 14}, **ok)[0]
    assert item_rules.validate_item({"hero_id": "vald", "name": "Кольчуга ярла", "kind": "armor"}, **ok)[0]["armor"] == "heavy"
    assert item_rules.validate_item({"hero_id": "vald", "name": "Плащ", "kind": "armor"}, **ok)[0]["armor"] == "light"   # тип ставит сервер


def test_items_that_reveal_the_plot_or_duplicate_are_refused():
    hidden = ["В мешочке пергамент «Не открывайте трюм до третьего удара»"]
    ok = dict(hero_ids=["vald"], hidden_texts=hidden, banned_words=[], secret_names=["Тьёдвар"], inventory=["Нож"])
    assert "сюжет" in item_rules.validate_item({"hero_id": "vald", "name": "Пергамент", "kind": "trinket",
                                                "note": "Не открывайте трюм до третьего удара"}, **ok)[1]
    assert "тайное имя" in item_rules.validate_item({"hero_id": "vald", "name": "Кольцо Тьёдвара", "kind": "trinket"}, **ok)[1]
    assert "уже есть" in item_rules.validate_item({"hero_id": "vald", "name": "нож", "kind": "tool"}, **ok)[1]
    assert item_rules.validate_item({"hero_id": "vald", "name": "Верёвка", "kind": "tool"}, **ok)[0]


def vald_astrid(client):
    g = Game(client, heroes=("vald", "astrid"))
    g.start()
    return g


def run_turn(g, ai_items, extra_script=()):
    """Ход Вальда и Астрид с одним общим рассказом, в котором ИИ предлагает предметы."""
    parse = {"actions": [dict(COOK, hero_id="vald"), DECK]}
    narrate = {"public": "Палуба скрипит.", "blocks": {}, "items": ai_items}
    ai = MockAIClient([parse, narrate, *extra_script])
    service.set_ai_client_for_tests(ai)
    a, v = g.connect("astrid"), g.connect("vald")
    g.dice(15, 15, 15)
    cards = both_declare(g, None, texts=("Готовлю похлёбку", "Осматриваю палубу"), heroes=("vald", "astrid"))
    for h, c in cards.items():
        g.send(h, "roll.perform", action_id=c["action_id"])
    narration(a)
    wait_for(lambda: g.hand_state("astrid")["turn"]["no"] == 2)
    return ai


def test_ai_items_are_checked_granted_and_a_found_weapon_raises_attack(client):
    g = vald_astrid(client)
    items = [{"hero_id": "vald", "name": "Ржавый тесак", "kind": "weapon", "attack": 12},
             {"hero_id": "vald", "name": "Меч богов", "kind": "weapon", "attack": 40},          # слишком сильный
             {"hero_id": "vald", "name": "Яд мгновенной смерти", "kind": "trinket"},              # убивает с одного удара
             {"hero_id": "astrid", "name": "Горький отвар", "kind": "medicine", "heal_hp": 20, "side_effect": "тошнит"}]
    run_turn(g, items)
    v, a = g.hand_state("vald")["hero"], g.hand_state("astrid")["hero"]
    assert "Ржавый тесак" in v["inventory"] and "Меч богов" not in v["inventory"] and "Яд мгновенной смерти" not in v["inventory"]
    assert v["attack"] == 12                                                  # без оружия было 8
    assert "Горький отвар" in a["inventory"] and a["attack"] == 20
    g.close()


def test_no_more_than_three_ai_items_per_scene(client):
    g = vald_astrid(client)
    five = [{"hero_id": "vald", "name": f"Безделушка {i}", "kind": "trinket"} for i in range(5)]
    run_turn(g, five)
    assert len([i for i in g.hand_state("vald")["hero"]["inventory"] if i.startswith("Безделушка")]) == 3
    g.close()


def test_medicine_heals_without_a_roll_leaves_a_side_effect_and_is_used_up(client):
    g = vald_astrid(client)
    med = {"hero_id": "astrid", "name": "Горький отвар", "kind": "medicine", "heal_hp": 20, "side_effect": "тошнит"}
    run_turn(g, [med], extra_script=[{"public": "Астрид морщится.", "blocks": {}}])
    set_hero_hp("astrid", 50)
    card = g.say("astrid", "Выпиваю Горький отвар")
    assert card["card"]["action_type"] == "use_item" and card["card"]["no_roll"] is True and card["card"]["heal_hp"] == 20
    g.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: g.hand_state("astrid")["turn"]["declared"])
    skip_others(g, "astrid")
    wait_for(lambda: g.hand_state("astrid")["turn"]["no"] == 3)
    h = g.hand_state("astrid")["hero"]
    assert h["hp"] == 70 and "Горький отвар" not in h["inventory"]
    nxt = g.say("astrid", "Осматриваю палубу")
    assert nxt["card"]["mode"] == "disadvantage" and "тошнит" in nxt["card"]["edge_reasons"]    # побочный эффект
    g.close()


# ================================================================================== допрос с рычагом
def test_interrogation_plan_rules():
    reveals = intr.normalize_reveals({1: {"text": "а", "importance": "common"}, 2: {"text": "б", "importance": "common"},
                                      3: {"text": "в", "importance": "important"}})
    assert intr.levels_without_roll(0, reveals, 0, False) == []                # без рычага бросок нужен
    assert intr.levels_without_roll(0, reveals, 1, False) == [1]               # рычаг и обычная тайна: без броска
    assert intr.levels_without_roll(0, reveals, 2, False) == [1, 2]            # два рычага дают бонус: ещё слой
    assert intr.levels_without_roll(0, reveals, 1, True) == []                 # упрямого рычаг не берёт
    assert intr.levels_without_roll(2, reveals, 2, False) == []                # важная тайна: только бросок
    assert intr.roll_is_hard(2, reveals, False) is True and intr.roll_is_hard(0, reveals, False) is False
    assert intr.roll_is_hard(0, reveals, True) is True                         # упрямый: бросок с помехой
    legacy = intr.normalize_reveals({1: "слабый", 2: "сильный"})
    assert legacy[1]["importance"] == "common" and legacy[2]["importance"] == "important"


def test_scenario_marks_every_secret_common_or_important():
    from app.engine import content
    npc = next(n for n in content.get_scenario("ship_without_crew")["npcs"] if n["id"] == "tyodvar")
    assert {r["importance"] for r in npc["reveals"].values()} == {"common", "important"}


def to_hold(g, ws):
    for zone in ("deck", "hold"):
        g.send("astrid", "move.step", target_zone=zone)
        from helpers import until_state
        until_state(ws, lambda s, z=zone: s["view"]["zone_id"] == z)


def test_leverage_gives_the_common_secret_without_a_roll_and_the_important_one_needs_a_hard_roll(game):
    a = game.connect("astrid")
    game.connect("eirik")
    to_hold(game, a)
    card = game.say("astrid", "Допрашиваю Тьёдвара, приставляю нож к горлу")
    assert card["card"]["action_type"] == "interrogate" and card["card"]["no_roll"] is True
    game.send("astrid", "action.confirm", action_id=card["action_id"])
    wait_for(lambda: game.hand_state("astrid")["turn"]["declared"])
    skip_others(game, "astrid")
    until_text(a, "Стража идёт за мной")                                      # обычная тайна без броска
    wait_for(lambda: game.hand_state("astrid")["turn"]["phase"] == "declaring")
    again = game.say("astrid", "Допрашиваю Тьёдвара, приставляю нож к горлу")
    assert again["card"]["no_roll"] is False and "тайна важная" in again["card"]["edge_reasons"]
    assert again["card"]["mode"] is None                                      # рычаг (преимущество) и важность (помеха) гасят друг друга
    plain = game.say("astrid", "Допрашиваю Тьёдвара")
    assert plain["card"]["mode"] == "disadvantage"                            # без рычага важная тайна идёт с помехой


def test_interrogation_without_leverage_always_needs_a_roll(game):
    a = game.connect("astrid")
    game.connect("eirik")
    to_hold(game, a)
    card = game.say("astrid", "Допрашиваю Тьёдвара")
    assert card["card"]["no_roll"] is False and card["card"]["roll_required"] is True


def test_a_server_restart_in_the_middle_of_parsing_does_not_freeze_the_turn(game):
    """Фоновая задача разбора пропала вместе с процессом: при подключении игрока фаза возвращается в ход к броскам."""
    import os
    import sqlite3
    a, e = game.connect("astrid"), game.connect("eirik")
    ca = game.say("astrid", "Осматриваю палубу")
    game.send("astrid", "action.confirm", action_id=ca["action_id"])
    wait_for(lambda: game.hand_state("astrid")["turn"]["declared"])
    skip_others(game, "astrid")
    wait_for(lambda: phase(game) == "rolling")
    con = sqlite3.connect(os.environ["DATABASE_URL"].split("///", 1)[1])
    con.execute("UPDATE game_session SET round_phase = 'parsing'")
    con.execute("UPDATE player_binding SET turn_status = 'action_chosen' WHERE hero_id = 'astrid'")
    con.commit()
    con.close()
    assert phase(game) == "parsing"
    game.connect("astrid")                                              # игрок вернулся после перезапуска
    wait_for(lambda: phase(game) == "rolling", tries=100)
