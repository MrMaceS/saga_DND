"""Модель Free-Flow (бывший раундовый барьер): герои действуют независимо, без «Закончить ход»."""
import pytest

from app.engine.flow import ActionDraft, FlowState, MIN_TICK_EVERY, tick_every


def test_S_01_no_barrier_one_hero_resolves_while_others_still_think():
    fs = FlowState()
    fs.submit(ActionDraft("a"))
    fs.submit(ActionDraft("b"))
    assert fs.confirm("a") is True
    assert fs.resolve("a") == 2                       # «а» применился сразу
    assert fs.status["b"] == "thinking"               # «б» не ждали и не трогали


def test_S_02_resolve_requires_a_confirmed_roll():
    fs = FlowState()
    fs.submit(ActionDraft("a"))
    with pytest.raises(RuntimeError):
        fs.resolve("a")                               # черновик без подтверждения бросить нельзя


def test_S_03_double_roll_is_rejected():
    fs = FlowState()
    fs.submit(ActionDraft("a"))
    fs.confirm("a")
    fs.resolve("a")
    with pytest.raises(RuntimeError):
        fs.resolve("a")


def test_S_04_new_draft_replaces_old_and_cancel_frees_the_hero():
    fs = FlowState()
    fs.submit(ActionDraft("a", raw_text="первое"))
    fs.submit(ActionDraft("a", raw_text="второе"))
    assert fs.drafts["a"].raw_text == "второе"
    fs.cancel("a")
    assert fs.status["a"] == "idle" and "a" not in fs.drafts


def test_S_05_free_actions_without_a_roll_do_not_advance_the_world():
    fs = FlowState()
    fs.submit(ActionDraft("a", roll_required=False))
    assert fs.confirm("a") is False
    assert fs.beat == 1 and fs.status["a"] == "idle"


def test_S_06_downed_hero_cannot_act_and_split_party_is_independent():
    fs = FlowState()
    fs.down("a")
    with pytest.raises(RuntimeError):
        fs.submit(ActionDraft("a"))
    fs.submit(ActionDraft("b"))                       # раненый «а» не блокирует «б»
    fs.confirm("b")
    fs.resolve("b")


def test_S_07_clocks_tick_every_n_beats_where_n_is_the_number_of_active_heroes():
    assert tick_every(1) == MIN_TICK_EVERY == 2 and tick_every(2) == 2 and tick_every(4) == 4   # минимум 2
    for heroes, per_tick in ((2, 2), (4, 4)):
        fs = FlowState()
        ticks = []
        for _ in range(2 * per_tick):
            fs.submit(ActionDraft("a"))
            fs.confirm("a")
            fs.resolve("a")
            ticks.append(fs.should_tick_clocks(heroes))
        assert ticks.count(True) == 2
