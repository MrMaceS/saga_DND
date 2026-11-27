"""Тесты DiceRoller: один d20 или два (преимущество и помеха), шкала результата."""
import random

import pytest

from app.engine.dice import DiceRoller
from engine.rules import Outcome


def test_scale_roll_single_die_uses_preset():
    roller = DiceRoller(preset=[10, 1, 20])
    r1 = roller.roll_scale(modifier=2)
    assert (r1.dice, r1.natural, r1.total, r1.mode, r1.outcome) == ((10,), 10, 12, None, Outcome.THREE_QUARTERS)
    r2 = roller.roll_scale(modifier=9)
    assert r2.natural == 1 and r2.outcome == Outcome.CRITICAL_FAIL and r2.share == 0.0
    r3 = roller.roll_scale(modifier=-5)
    assert r3.natural == 20 and r3.outcome == Outcome.FULL and r3.share == 1.0


def test_advantage_takes_the_better_of_two_dice_and_server_rolls_the_second():
    r = DiceRoller(preset=[4, 15]).roll_scale(2, "advantage")
    assert r.dice == (4, 15) and r.natural == 15 and r.total == 17 and r.outcome == Outcome.FULL


def test_disadvantage_takes_the_worse_and_natural_one_on_either_die_fails():
    r = DiceRoller(preset=[15, 4]).roll_scale(2, "disadvantage")
    assert r.natural == 4 and r.total == 6 and r.outcome == Outcome.QUARTER
    low = DiceRoller(preset=[18, 1]).roll_scale(5, "disadvantage")
    assert low.natural == 1 and low.outcome == Outcome.CRITICAL_FAIL
    assert DiceRoller(preset=[1, 18]).roll_scale(5, "advantage").outcome == Outcome.FULL   # лучший кубик решает


def test_no_mode_rolls_exactly_one_die():
    roller = DiceRoller(preset=[9])
    assert roller.roll_scale(0).dice == (9,)
    with pytest.raises(RuntimeError, match="исчерпан"):
        roller.roll_scale(0)


def test_d6_uses_preset():
    assert DiceRoller(preset=[4]).roll_d6() == 4


def test_preset_out_of_range_raises():
    with pytest.raises(ValueError):
        DiceRoller(preset=[0]).roll_scale(0)
    with pytest.raises(ValueError):
        DiceRoller(preset=[21]).roll_scale(0)


def test_rng_is_reproducible_with_seed():
    a = DiceRoller(rng=random.Random(42)).roll_scale(0, "advantage")
    b = DiceRoller(rng=random.Random(42)).roll_scale(0, "advantage")
    assert a.dice == b.dice
