"""Единый бросатель кубиков сервера. В DEV его можно подменить (тесты, отладка)."""
import random
from contextlib import contextmanager
from contextvars import ContextVar

from app.config import settings
from app.engine.dice import DiceRoller, PrerolledRoller

_roller: DiceRoller | None = None


_override: ContextVar = ContextVar("dice_override", default=None)


def get_roller() -> DiceRoller:
    over = _override.get()
    if over is not None:
        return over
    return base_roller()


def base_roller() -> DiceRoller:
    global _roller
    if _roller is None:
        rng = random.Random(settings.dice_seed) if settings.dice_seed is not None else None
        _roller = DiceRoller(rng=rng)
    return _roller


def set_roller(roller: DiceRoller | None) -> None:
    global _roller
    _roller = roller


def set_preset(values: list[int]) -> None:
    set_roller(DiceRoller(preset=values))


@contextmanager
def prerolled(dice: list[int] | None):
    """Разрешение хода: проверка героя использует кубики, брошенные им заранее (если они есть)."""
    token = _override.set(PrerolledRoller(base_roller(), dice) if dice else None)
    try:
        yield
    finally:
        _override.reset(token)
