"""Чистая модель Free-Flow: у каждого героя свой поток «заявка -> подтверждение -> бросок -> результат».

Нет ни фаз раунда, ни барьера «все закончили ход»: герои действуют параллельно и независимо.
Единственный общий счётчик — «такт мира» (beat): он растёт после каждого разрешённого броска,
а часы угроз тикают раз в tick_every(активные герои) тактов.
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from engine import rules

MIN_TICK_EVERY = 2
COUNTERSTRIKE_WINDOW = 2          # окно в тактах мира
MAX_COUNTERSTRIKES_IN_WINDOW = 1  # не больше одной контратаки по герою за окно


def tick_every(active_heroes: int) -> int:
    """Такт часов привязан к числу активных героев: один «круг» действий отряда = один тик (минимум 2)."""
    return max(MIN_TICK_EVERY, int(active_heroes))


class HeroState(str, Enum):
    IDLE = "idle"
    THINKING = "thinking"
    AWAITING_ROLL = rules.TURN_AWAITING_ROLL
    DOWNED = "downed"


@dataclass
class ActionDraft:
    hero_id: str
    raw_text: str | None = None
    parsed: dict[str, Any] | None = None
    roll_required: bool = True


@dataclass
class FlowState:
    beat: int = 1
    status: dict[str, str] = field(default_factory=dict)
    drafts: dict[str, ActionDraft] = field(default_factory=dict)

    def _state(self, hero_id: str) -> str:
        return self.status.get(hero_id, HeroState.IDLE.value)

    def submit(self, draft: ActionDraft) -> None:
        if not rules.can_act(self._state(draft.hero_id)) and self._state(draft.hero_id) != HeroState.AWAITING_ROLL.value:
            raise RuntimeError("герой не может действовать")
        self.drafts[draft.hero_id] = draft            # новая заявка заменяет прежнюю
        self.status[draft.hero_id] = HeroState.THINKING.value

    def confirm(self, hero_id: str) -> bool:
        """True — теперь герой ждёт броска; False — действие без броска, герой свободен."""
        draft = self.drafts.get(hero_id)
        if draft is None:
            raise RuntimeError("нет заявки")
        if draft.roll_required:
            self.status[hero_id] = HeroState.AWAITING_ROLL.value
            return True
        del self.drafts[hero_id]
        self.status[hero_id] = HeroState.IDLE.value
        return False

    def cancel(self, hero_id: str) -> None:
        self.drafts.pop(hero_id, None)
        if self._state(hero_id) != HeroState.DOWNED.value:
            self.status[hero_id] = HeroState.IDLE.value

    def resolve(self, hero_id: str) -> int:
        """Бросок героя применён сразу; остальных он не ждёт и не трогает. Возвращает новый такт мира."""
        if self._state(hero_id) != HeroState.AWAITING_ROLL.value:
            raise RuntimeError("герой не ждёт броска")
        del self.drafts[hero_id]
        self.status[hero_id] = HeroState.IDLE.value
        self.beat += 1
        return self.beat

    def down(self, hero_id: str) -> None:
        self.drafts.pop(hero_id, None)
        self.status[hero_id] = HeroState.DOWNED.value

    def should_tick_clocks(self, active_heroes: int = MIN_TICK_EVERY) -> bool:
        return self.beat % tick_every(active_heroes) == 0
