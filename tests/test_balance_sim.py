"""Автотест-симулятор баланса (раздел 7): настроенные числа врагов и порогов ран держат цель боя.

Цель: бой четырёх героев против двух обычных врагов идёт 4-6 раундов, смерть героя случается в 5-10% боёв;
против трёх врагов или босса опасность выше; волк почти безопасен. Модель и таблица: tools/balance_sim.py."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import balance_sim as sim  # noqa: E402

N, SEED = 3000, 11


@pytest.fixture(scope="module")
def table():
    return {name: sim.run("random4", kinds, N, SEED) for name, kinds in sim.SCENARIOS.items()}


def test_two_regular_enemies_take_four_to_six_rounds_and_kill_a_hero_in_five_to_ten_percent(table):
    for name in ("2 стража", "2 чужака"):
        r = table[name]
        assert 4.0 <= r["mean_rounds"] <= 6.0 and r["rounds_4_6"] >= 0.85, (name, r)
        assert 0.05 <= r["p_any_death"] <= 0.10, (name, r)


def test_assassins_are_more_dangerous_than_guards(table):
    assert table["2 убийцы"]["p_any_death"] > table["2 стража"]["p_any_death"]
    assert 4.0 <= table["2 убийцы"]["mean_rounds"] <= 6.0


def test_three_enemies_and_bosses_are_more_dangerous_than_two_regular_enemies(table):
    base = table["2 стража"]["p_any_death"]
    for name in ("3 стража", "Белый вожак", "Хладный Должник"):
        assert table[name]["p_any_death"] > base * 2, (name, table[name])
    assert table["3 стража"]["mean_rounds"] > table["2 стража"]["mean_rounds"]
    assert 4.0 <= table["Белый вожак"]["mean_rounds"] <= 7.0                 # 250 хп: долгий, но не бесконечный бой


def test_the_wolf_is_almost_harmless(table):
    r = table["волк (1)"]
    assert r["p_any_death"] < 0.01 and r["mean_rounds"] <= 2.0 and r["p_win"] > 0.99


def test_a_party_usually_wins_and_a_wipe_is_rare(table):
    for name, r in table.items():
        assert r["p_win"] >= 0.95, (name, r)
        assert r["p_wipe"] <= 0.03, (name, r)


def test_the_specification_table_hp_would_miss_the_goal():
    """Показываем, почему обычные враги стоят 100 хп: с хп 50 из таблицы бой короче трёх раундов и без смертей."""
    r = sim.run("random4", ["fog_guard"] * 2, 1500, SEED, overrides={"fog_guard": {"hp": 50}})
    assert r["mean_rounds"] < 3.5 and r["p_any_death"] < 0.02


def test_simulator_uses_the_same_numbers_as_the_game():
    from app.engine import content
    from engine import rules
    guard = content.enemies_catalog()["fog_guard"]
    assert sim.ENEMIES["fog_guard"] == guard
    assert (rules.WOUND_MIN_DAMAGE, rules.HEAVY_WOUND_MIN_DAMAGE) == (20, 40)
    assert guard["hp"] == 100 and guard["attack_source"] == "tuned"


def test_results_are_reproducible_for_a_seed():
    a = sim.run("random4", ["fog_guard"] * 2, 400, 5)
    b = sim.run("random4", ["fog_guard"] * 2, 400, 5)
    assert a == b
