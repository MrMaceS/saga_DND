import random
from dataclasses import dataclass
from engine import rules


@dataclass(frozen=True)
class ScaleRoll:
    """Бросок по шкале: один d20 или два (преимущество, помеха). Всё считает сервер."""
    dice: tuple[int, ...]      # первым идёт кубик игрока, вторым (если есть) кубик сервера
    natural: int               # засчитанный кубик
    modifier: int
    total: int
    mode: str | None           # "advantage" | "disadvantage" | None
    outcome: rules.Outcome

    @property
    def share(self) -> float:
        return rules.share_of(self.outcome)


class DiceRoller:
    """Бросает кубики. RNG передаётся снаружи для тестируемости."""

    def __init__(self, rng: random.Random | None = None, preset: list[int] | None = None):
        """
        rng: генератор случайных чисел (по умолчанию SystemRandom).
        preset: фиксированная последовательность значений для тестов.
                Если задана, броски берут первые N значений из preset.
        """
        self._rng = rng or random.SystemRandom()
        self._preset = list(preset) if preset else None
        self._preset_idx = 0

    def _next_value(self, sides: int) -> int:
        if self._preset is not None:
            if self._preset_idx >= len(self._preset):
                raise RuntimeError("preset исчерпан")
            value = self._preset[self._preset_idx]
            self._preset_idx += 1
            if not 1 <= value <= sides:
                raise ValueError(f"preset значение {value} вне диапазона 1..{sides}")
            return value
        return self._rng.randint(1, sides)

    def roll_scale(self, modifier: int = 0, mode: str | None = None) -> ScaleRoll:
        """d20 + модификатор по шкале. С преимуществом или помехой второй кубик бросает сервер."""
        dice = [self._next_value(20)]
        if mode in (rules.ADVANTAGE, rules.DISADVANTAGE):
            dice.append(self._next_value(20))
        natural = rules.pick_die(dice, mode)
        total = natural + modifier
        return ScaleRoll(dice=tuple(dice), natural=natural, modifier=modifier, total=total, mode=mode,
                         outcome=rules.score_outcome(natural, total))

    def roll_d6(self) -> int:
        return self._next_value(6)


class PrerolledRoller:
    """Бросатель для разрешения хода: первая проверка использует кубики, которые игрок бросил кнопкой, остальное
    (раны, второй кубик, если режим изменился) бросает обычный бросатель сервера."""

    def __init__(self, base: DiceRoller, dice: list[int]):
        self._base = base
        self._dice = list(dice)

    def roll_scale(self, modifier: int = 0, mode: str | None = None) -> ScaleRoll:
        if not self._dice:
            return self._base.roll_scale(modifier, mode)
        need = 2 if mode in (rules.ADVANTAGE, rules.DISADVANTAGE) else 1
        dice = self._dice[:need]
        self._dice = []                                       # предбросок тратится на одну проверку
        while len(dice) < need:
            dice.append(self._base.roll_scale(0).dice[0])
        natural = rules.pick_die(dice, mode)
        total = natural + modifier
        return ScaleRoll(dice=tuple(dice), natural=natural, modifier=modifier, total=total, mode=mode,
                         outcome=rules.score_outcome(natural, total))

    def roll_d6(self) -> int:
        return self._base.roll_d6()
