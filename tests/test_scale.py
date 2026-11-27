"""Шкала результата, преимущество и помеха (GAMEPLAY_VISION, разделы 3 и 5), шансы из спецификации."""
import itertools

import pytest

from engine import rules as r
from engine.rules import Outcome


@pytest.mark.parametrize("natural,total,expected", [
    (1, 30, Outcome.CRITICAL_FAIL),            # натуральная 1 всегда провал, любые бонусы
    (20, -4, Outcome.FULL),                    # натуральная 20 всегда полный ответ
    (2, 3, Outcome.FAIL), (3, 1, Outcome.FAIL), (3, 3, Outcome.FAIL),   # 1-3
    (2, 4, Outcome.QUARTER), (4, 6, Outcome.QUARTER),                  # 4-6
    (5, 7, Outcome.HALF), (7, 9, Outcome.HALF),                        # 7-9
    (8, 10, Outcome.THREE_QUARTERS), (9, 12, Outcome.THREE_QUARTERS),  # 10-12
    (10, 13, Outcome.FULL), (19, 25, Outcome.FULL),                    # 13 и больше
])
def test_scale_boundaries(natural, total, expected):
    assert r.score_outcome(natural, total) == expected


@pytest.mark.parametrize("bad", [0, 21, -1])
def test_scale_rejects_invalid_d20(bad):
    with pytest.raises(ValueError):
        r.score_outcome(bad, 10)


def test_shares_are_quarters_and_failures_get_nothing():
    assert [r.share_of(o) for o in Outcome] == [0.0, 0.0, 0.25, 0.5, 0.75, 1.0]
    assert [r.is_success(o) for o in Outcome] == [False, False, True, True, True, True]


def test_outcome_is_monotonic_in_total_for_a_fixed_natural():
    order = list(Outcome)
    for natural in range(2, 20):
        prev = 0
        for total in range(-5, 30):
            cur = order.index(r.score_outcome(natural, total))
            assert cur >= prev
            prev = cur


@pytest.mark.parametrize("adv,dis,expected", [
    (False, False, None), (True, False, "advantage"), (False, True, "disadvantage"),
    (True, True, None),                     # есть и то и другое: гасят друг друга, один кубик
])
def test_advantage_and_disadvantage_cancel(adv, dis, expected):
    assert r.resolve_mode(adv, dis) == expected


def test_pick_die():
    assert r.pick_die([4, 15], "advantage") == 15
    assert r.pick_die([4, 15], "disadvantage") == 4
    assert r.pick_die([7], None) == 7
    with pytest.raises(ValueError):
        r.pick_die([], None)


def _chances(modifier: int, mode: str | None) -> tuple[float, float]:
    """Точные шансы провала (в том числе натуральная 1) и полного ответа перебором всех пар кубиков."""
    pairs = list(itertools.product(range(1, 21), repeat=2)) if mode else [(n, 0) for n in range(1, 21)]
    fail = full = 0
    for a, b in pairs:
        n = r.pick_die([a, b] if mode else [a], mode)
        out = r.score_outcome(n, n + modifier)
        fail += out in r.FAILURES
        full += out == Outcome.FULL
    return fail / len(pairs), full / len(pairs)


def test_chances_for_stat_two_match_the_specification():
    """Раздел 3: при характеристике 2 обычно провал 5% и полный ответ 50%; преимущество 0% и 75%; помеха 10% и 25%."""
    fail, full = _chances(2, None)
    assert (round(fail, 2), round(full, 2)) == (0.05, 0.50)
    fail, full = _chances(2, "advantage")
    assert (round(fail, 2), round(full, 2)) == (0.00, 0.75)         # 0,25% округляется до 0%
    fail, full = _chances(2, "disadvantage")
    assert (round(fail, 2), round(full, 2)) == (0.10, 0.25)         # 9,75% округляется до 10%


@pytest.mark.parametrize("share,levels,expected", [
    (0.0, 3, 0), (0.25, 3, 1), (0.5, 3, 2), (0.75, 3, 2), (1.0, 3, 3),
    (0.25, 2, 1), (0.5, 2, 1), (0.75, 2, 2), (1.0, 2, 2),             # минимум один уровень при любом успехе
    (0.25, 1, 1), (0.5, 4, 2), (0.0, 0, 0),
])
def test_levels_revealed_is_round_of_share_with_minimum_one(share, levels, expected):
    assert r.levels_revealed(share, levels) == expected


def test_old_numeric_tags_are_replaced_by_advantage_and_disadvantage():
    adv, dis, why = r.edge_from_tags(["prepared", "careful", "rushed"])
    assert adv and dis and set(why) == {"подготовка", "осторожность", "спешка"}
    assert r.edge_from_tags(["noisy"])[:2] == (False, True)
    assert r.edge_from_tags(["with_partner"])[:2] == (True, False)
    assert r.edge_from_tags(["alone", "dark", "no_light", "fog"])[:2] == (False, True)
    assert r.edge_from_tags(["неизвестный", "shiny"]) == (False, False, [])     # чужие теги числа не двигают
    assert r.interrogation_edge("torture", False)[:2] == (False, True)
    assert r.interrogation_edge("persuade", True)[:2] == (True, False)
    assert r.interrogation_edge("torture", True)[:2] == (True, True)            # рычаг и шум гасят друг друга


def test_difficulty_never_depends_on_player_count_anywhere_in_the_scale_api():
    for fn in (r.score_outcome, r.resolve_mode, r.pick_die, r.edge_from_tags, r.levels_revealed):
        assert not any("player" in p for p in __import__("inspect").signature(fn).parameters)
