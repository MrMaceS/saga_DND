"""Тесты базовых правил. Идентификаторы R-xx соответствуют docs/TEST_PLAN.md."""

import pytest

from engine import rules as r
from engine.rules import BodyPart

ADJ = {
    "deck": ["pier", "hold", "mast", "cabin"], "hold": ["deck"], "mast": ["deck"],
    "cabin": ["deck"], "pier": ["deck", "rocks"], "rocks": ["pier", "trail"],
    "trail": ["rocks"], "island": [],
}


# ------------------------------------------------ R-01 старая таблица по сложности (бой и лечение, до шага 3)




# ------------------------------------------------ R-02 числовая сложность осталась только у боя и лечения




# ------------------------------------------------ R-03 раны




def test_body_part_from_d6_covers_all_faces():
    mapping = [r.body_part_from_d6(i) for i in range(1, 7)]
    assert mapping == [BodyPart.HEAD, BodyPart.TORSO, BodyPart.TORSO,
                       BodyPart.ARM, BodyPart.ARM, BodyPart.LEG]
    for bad in (0, 7):
        with pytest.raises(ValueError):
            r.body_part_from_d6(bad)








# ------------------------------------------------ R-04 защита и контратака


























def test_melee_planning_by_zone_distance():
    assert r.plan_melee(ADJ, "pier", "pier") == "in_zone"
    assert r.plan_melee(ADJ, "deck", "pier") == "needs_move"
    assert r.plan_melee(ADJ, "deck", "rocks") == "impossible"
    assert r.plan_melee(ADJ, "deck", "island") == "impossible"


def test_interrogation_only_for_captives_in_same_zone():
    assert r.interrogation_allowed("captive", "deck", "deck")
    assert not r.interrogation_allowed("free", "deck", "deck")
    assert not r.interrogation_allowed("captive", "hold", "deck")


# ------------------------------------------------ R-05 лечение и «при смерти»








# ------------------------------------------------ R-06 часы угроз
@pytest.mark.parametrize("filled,segments,stage", [
    (0, 4, "quiet"), (1, 6, "quiet"), (1, 3, "uneasy"), (2, 6, "uneasy"),
    (3, 6, "uneasy"), (2, 3, "near_doom"), (4, 6, "near_doom"), (4, 4, "near_doom"),
])
def test_clock_stage(filled, segments, stage):
    assert r.clock_stage(filled, segments) == stage


def test_clock_view_hides_unknown_threats():
    assert r.clock_view(False, 3, 2, 4) == {"visible": False}   # локация не посещена
    assert r.clock_view(True, 0, 2, 4) == {"visible": False}    # никто ничего не знает


def test_clock_view_hint_has_no_name_and_no_numbers():
    view = r.clock_view(True, 1, 2, 6)
    assert view == {"visible": True, "named": False, "stage": "uneasy"}
    assert "filled" not in view and "segments" not in view


def test_clock_view_scouted_shows_numbers():
    assert r.clock_view(True, 2, 3, 4) == {"visible": True, "named": True, "filled": 3, "segments": 4}
    assert r.clock_view(True, 3, 3, 4)["named"] is True


def test_clocks_do_not_tick_until_location_is_visited():
    clocks = [{"id": "anchor", "location": "ship", "filled": 0, "segments": 4},
              {"id": "frost", "location": "bay", "filled": 0, "segments": 4}]
    new, full = r.tick_clocks(clocks, active_locations={"ship"})
    assert new[0]["filled"] == 1 and new[1]["filled"] == 0 and full == []
    assert clocks[0]["filled"] == 0               # исходные данные не мутируют
    new, _ = r.tick_clocks(new, active_locations={"ship", "bay"})
    assert new[1]["filled"] == 1                  # после посещения пошли


def test_clocks_stop_at_full_and_report_once():
    clocks = [{"id": "x", "location": "ship", "filled": 2, "segments": 3}]
    clocks, full = r.tick_clocks(clocks, {"ship"})
    assert full == ["x"] and clocks[0]["filled"] == 3
    clocks, full = r.tick_clocks(clocks, {"ship"})
    assert full == [] and clocks[0]["filled"] == 3


def test_resolved_clocks_do_not_tick():
    clocks = [{"id": "x", "location": "ship", "filled": 1, "segments": 3, "resolved": True}]
    new, _ = r.tick_clocks(clocks, {"ship"})
    assert new[0]["filled"] == 1


def test_empty_visited_location_keeps_ticking():
    clocks = [{"id": "x", "location": "ship", "filled": 0, "segments": 3}]
    active = {"ship"}           # герои ушли, но локация уже активирована ранее
    for _ in range(2):
        clocks, _ = r.tick_clocks(clocks, active)
    assert clocks[0]["filled"] == 2


# ------------------------------------------------ R-07 зоны, окрик, шёпот
def test_zone_distance():
    assert r.zone_distance(ADJ, "deck", "deck") == 0
    assert r.zone_distance(ADJ, "deck", "pier") == 1
    assert r.zone_distance(ADJ, "deck", "rocks") == 2
    assert r.zone_distance(ADJ, "hold", "trail") == 4
    assert r.zone_distance(ADJ, "deck", "island") is None


def test_shout_gets_disadvantage_at_distance_or_at_night():
    assert r.shout_disadvantage(1, False) is False
    assert r.shout_disadvantage(1, True) is True
    assert r.shout_disadvantage(2, False) is True
    with pytest.raises(ValueError):
        r.shout_disadvantage(0, False)


def test_whisper_only_inside_zone():
    assert r.can_whisper("deck", "deck")
    assert not r.can_whisper("deck", "pier")


def test_location_cap_of_five():
    full = {"a", "b", "c", "d", "e"}
    assert r.can_open_location({"a", "b", "c", "d"}, "f")
    assert not r.can_open_location(full, "f")
    assert r.can_open_location(full, "f", leaving_last=True)
    assert r.can_open_location(full, "a")                        # уже занята


# ------------------------------------------------ R-08 согласие, ход, голосования
def test_consent_status():
    assert r.consent_status(["eirik"], {}) == "pending"
    assert r.consent_status(["eirik"], {"eirik": "accept"}) == "confirmed"
    assert r.consent_status(["eirik"], {"eirik": "decline"}) == "declined"
    assert r.consent_status(["a", "b"], {"a": "accept"}) == "pending"
    assert r.consent_status(["a", "b"], {"a": "accept", "b": "decline"}) == "declined"
    assert r.consent_status([], {}) == "confirmed"


def test_round_ready_rules():
    assert r.all_ready({"a": "turn_ended", "b": "turn_ended"})
    assert not r.all_ready({"a": "turn_ended", "b": "thinking"})
    assert not r.all_ready({"a": "action_chosen", "b": "turn_ended"})
    assert r.all_ready({"a": "turn_ended", "b": "downed"})
    assert r.all_ready({"a": "turn_ended", "b": "ai"})
    assert r.all_ready({"a": "turn_ended", "b": "away"})
    assert not r.all_ready({})


def test_unanimous_vote():
    assert r.vote_passes("unanimous", {"a": True, "b": True, "c": True, "d": True}, 4) is True
    assert r.vote_passes("unanimous", {"a": True, "b": True, "c": True}, 4) is None
    assert r.vote_passes("unanimous", {"a": True, "b": False}, 4) is False


def test_majority_vote():
    assert r.vote_passes("majority", {"a": True, "b": True, "c": True}, 5) is True
    assert r.vote_passes("majority", {"a": False, "b": False, "c": False}, 5) is False
    assert r.vote_passes("majority", {"a": True, "b": True, "c": False, "d": False}, 5) is None
    assert r.vote_passes("majority", {"a": True, "b": True, "c": False, "d": False}, 4) is False
    assert r.vote_passes("majority", {"a": True, "b": True, "c": True}, 4) is True
    assert r.vote_passes("majority", {"a": True, "b": True, "c": False}, 4) is None
    with pytest.raises(ValueError):
        r.vote_passes("dictator", {}, 4)


def test_vote_rules_match_design():
    assert r.SETTING_VOTE_RULE["cruelty"] == "unanimous"
    assert r.SETTING_VOTE_RULE["save_and_exit"] == "unanimous"
    assert r.SETTING_VOTE_RULE["reader"] == "majority"
    assert r.SETTING_VOTE_RULE["ambience"] == "majority"
    assert r.SETTING_VOTE_RULE["skip_cutscene"] == "majority"


# ------------------------------------------------ R-09 знание и утечки
FACTS = [
    {"id": "hold_noise", "level": 1, "known_by": ["astrid", "eirik"]},
    {"id": "letter", "level": 2, "known_by": ["sigrid"]},
]


def test_hero_sees_only_own_facts():
    assert [f["id"] for f in r.visible_facts(FACTS, "astrid")] == ["hold_noise"]
    assert [f["id"] for f in r.visible_facts(FACTS, "sigrid")] == ["letter"]
    assert r.visible_facts(FACTS, "vald") == []


def test_share_fact_requires_same_zone_and_knowledge():
    zones = {"astrid": "deck", "eirik": "deck", "sigrid": "rocks", "vald": "deck"}
    shared = r.share_fact(FACTS[0], "astrid", ["vald"], zones)
    assert shared["known_by"] == ["astrid", "eirik", "vald"]
    assert FACTS[0]["known_by"] == ["astrid", "eirik"]          # оригинал не изменён
    with pytest.raises(ValueError):
        r.share_fact(FACTS[0], "astrid", ["sigrid"], zones)       # далеко
    with pytest.raises(ValueError):
        r.share_fact(FACTS[1], "astrid", ["vald"], zones)         # не знает сам


def test_info_level_never_decreases_and_has_cap():
    assert r.raise_level(2, 1) == 2
    assert r.raise_level(1, 2) == 2
    assert r.raise_level(2, 9) == 3


@pytest.mark.parametrize("visited,scouted,rumored,state", [
    (True, 2, True, "visited"), (False, 1, True, "scouted"),
    (False, 0, True, "rumor"), (False, 0, False, "unknown"),
])
def test_location_state_precedence(visited, scouted, rumored, state):
    assert r.location_state(visited, scouted, rumored) == state


TASKS = [
    {"id": "hold", "level": 2, "known_by": ["astrid"], "updated_round": 3,
     "phrases": {1: "Прислушаться к стуку", 2: "Спуститься в трюм"}},
    {"id": "shore", "level": 1, "known_by": ["astrid", "eirik"], "updated_round": 1,
     "phrases": {1: "Следить за тенями", 2: "Осмотреть берег"}},
    {"id": "anchor", "level": 0, "known_by": ["astrid"], "updated_round": 5,
     "phrases": {1: "Проверить канат"}},
    {"id": "secret", "level": 3, "known_by": ["eirik"], "updated_round": 9,
     "phrases": {3: "Вскрыть печать"}},
]


def test_chips_use_only_known_things_in_hero_words():
    chips = r.build_chips(TASKS, "astrid", ["Осмотреться", "Прислушаться", "Подождать"])
    assert chips["story"] == ["Спуститься в трюм", "Следить за тенями"]
    assert "Проверить канат" not in chips["story"]            # уровень 0: герой не знает
    assert "Вскрыть печать" not in chips["story"]             # чужая тайна


def test_chips_are_limited_and_simple_chip_rotates():
    many = [{"id": str(i), "level": 1, "known_by": ["a"], "updated_round": i,
             "phrases": {1: f"Фраза {i}"}} for i in range(6)]
    chips = r.build_chips(many, "a", ["x", "y"], rotation=3)
    assert len(chips["story"]) == 3 and chips["simple"] == "y"
    assert chips["story"][0] == "Фраза 5"                       # свежие сверху
