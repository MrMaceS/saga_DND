"""Бой по хп (раздел 7): урон = атака × доля, защита симметрична, раны по частям тела, кровотечение, сдача врага."""
import pytest

from app.engine import combat
from engine import rules as r


# ---------------------------------------------------------------------------------- урон и защита
@pytest.mark.parametrize("attack,share,expected", [
    (20, 1.0, 20), (20, 0.75, 15), (20, 0.5, 10), (20, 0.25, 5), (20, 0.0, 0),
    (16, 0.75, 12), (10, 0.25, 3), (8, 0.5, 4), (75, 0.25, 19),            # округление половины вверх
])
def test_damage_is_attack_times_share(attack, share, expected):
    assert r.damage_dealt(attack, share) == expected


@pytest.mark.parametrize("attack,defense_share,expected", [
    (18, 1.0, 0),            # полный успех защиты: уклонился
    (18, 0.0, 18),           # провал: полный урон
    (20, 0.5, 10), (20, 0.75, 5), (20, 0.25, 15), (75, 1.0, 0), (80, 0.0, 80),
])
def test_defense_is_symmetric_to_attack(attack, defense_share, expected):
    assert r.damage_taken(attack, defense_share) == expected


def test_attack_and_defense_cover_the_whole_scale_without_gaps():
    for out in r.Outcome:
        s = r.share_of(out)
        assert r.damage_dealt(40, s) + r.damage_taken(40, s) == 40            # доля урона и доля уклонения дают целое


@pytest.mark.parametrize("bad", [-0.1, 1.1])
def test_damage_rejects_wrong_share(bad):
    with pytest.raises(ValueError):
        r.damage_dealt(10, bad)
    with pytest.raises(ValueError):
        r.damage_taken(10, bad)


# -------------------------------------------------------------------------------------------- раны
@pytest.mark.parametrize("damage,expected", [
    (0, None), (19, None), (20, r.Severity.LIGHT), (39, r.Severity.LIGHT), (40, r.Severity.HEAVY), (80, r.Severity.HEAVY),
])
def test_wound_severity_by_single_hit_damage(damage, expected):
    assert r.wound_severity_for_damage(damage) == expected


def test_leg_wound_gives_disadvantage_on_movement_and_jumps_arm_on_attacks():
    leg, arm, torso = (r.Wound(r.Severity.LIGHT, p) for p in (r.BodyPart.LEG, r.BodyPart.ARM, r.BodyPart.TORSO))
    assert r.wound_disadvantage([leg], "movement") and r.wound_disadvantage([leg], "pursuit")
    assert r.wound_disadvantage([leg], "combat") == [] and r.wound_disadvantage([leg], "search") == []
    assert r.wound_disadvantage([arm], "combat") and r.wound_disadvantage([arm], "movement") == []
    assert r.wound_disadvantage([torso], "combat") == [] and r.wound_disadvantage([], "combat") == []


def test_wounds_are_disadvantage_not_numeric_penalty():
    assert not hasattr(r, "total_wound_penalty") and not hasattr(r, "cells_used") and not hasattr(r, "is_downed")
    assert not hasattr(r.Wound(r.Severity.LIGHT, r.BodyPart.ARM), "penalty")


def test_only_a_bleeding_wound_costs_five_hp_per_action_and_wounds_do_not_stack():
    light = r.Wound(r.Severity.LIGHT, r.BodyPart.ARM)
    heavy = r.Wound(r.Severity.HEAVY, r.BodyPart.TORSO, bleeding=True)
    assert r.bleeding_loss([]) == 0 and r.bleeding_loss([light]) == 0
    assert r.bleeding_loss([heavy]) == 5
    assert r.bleeding_loss([heavy, r.Wound(r.Severity.HEAVY, r.BodyPart.LEG, bleeding=True)]) == 5


@pytest.mark.parametrize("share,expected", [(0.0, "none"), (0.25, "none"), (0.5, "stopped"), (0.75, "stopped"), (1.0, "healed")])
def test_bandage_results(share, expected):
    assert r.bandage_result(share) == expected


# ------------------------------------------------------------------------------------------ враги
def enemy(hp=50, hp_max=50, state="active"):
    return {"hp": hp, "hp_max": hp_max, "state": state, "attack": 18}


def test_hit_reduces_enemy_hp():
    e = enemy()
    assert combat.hit_enemy(e, 15) == ["enemy hit: -15"] and e["hp"] == 35 and e["state"] == "active"


def test_enemy_surrenders_at_twenty_percent_or_less():
    e = enemy()
    effects = combat.hit_enemy(e, 40)                       # остаётся 10 из 50: ровно 20%
    assert e["hp"] == 10 and e["state"] == "captive" and "enemy surrenders" in effects
    e2 = enemy()
    combat.hit_enemy(e2, 39)                                # остаётся 11: ещё держится
    assert e2["state"] == "active"
    assert r.surrenders(10, 50) and not r.surrenders(11, 50) and not r.surrenders(0, 50)


def test_boss_surrenders_by_the_same_rule():
    boss = enemy(250, 250)
    combat.hit_enemy(boss, 200)                             # 50 из 250: ровно 20%
    assert boss["state"] == "captive"


def test_killing_blow_defeats_and_hp_never_goes_negative():
    e = enemy(hp=10)
    assert "enemy defeated" in combat.hit_enemy(e, 99) and e["hp"] == 0 and e["state"] == "defeated"


def test_capture_never_kills_and_leaves_the_enemy_a_prisoner():
    e = enemy(hp=10)
    effects = combat.hit_enemy(e, 99, capture=True)
    assert e["hp"] == 1 and e["state"] == "captive" and "enemy defeated" not in effects


def test_only_standing_enemies_retaliate():
    assert combat.can_retaliate(enemy()) and combat.can_retaliate(enemy(state="engaged"))
    assert not combat.can_retaliate(enemy(state="captive")) and not combat.can_retaliate(enemy(state="defeated"))
    assert not combat.can_retaliate(enemy(hp=0))


@pytest.mark.parametrize("hp,expected", [(50, "цел"), (38, "цел"), (37, "ранен"), (21, "ранен"), (20, "тяжело ранен"),
                                         (11, "тяжело ранен"), (10, "при последнем издыхании"), (1, "при последнем издыхании"),
                                         (0, "повержен")])
def test_public_condition_words_hide_the_numbers(hp, expected):
    assert combat.condition_of(hp, 50) == expected
