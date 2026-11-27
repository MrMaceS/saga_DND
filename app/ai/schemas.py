from typing import Literal
from pydantic import BaseModel, Field, field_validator

from app.engine.abilities import CHECK_KINDS


class InterpreterSideAction(BaseModel):
    """Побочное действие (шёпот или окрик)."""
    type: Literal["shout", "whisper"]
    target_hero: str
    content: str


class InterpreterResponse(BaseModel):
    """Ответ интерпретатора действий."""
    hero_id: str
    action_type: Literal[
        "investigate", "sneak", "talk", "use_ability", "use_item", "give_item",
        "build", "ritual", "heal", "rescue", "resurrect", "move", "wait", "propose",
        "combat", "custom", "interrogate", "free_improvisation"
    ]
    target_zone: str | None = None
    target_task: str | None = None
    target_hero: str | None = None
    target_item: str | None = None
    target_enemy: str | None = None
    intent: str
    required_stat: Literal["strength", "agility", "wits", "spirit"]
    # Сложность выражается только преимуществом и помехой (раздел 3). Числа сложности ИИ не задаёт.
    advantage: bool = False          # подготовка, инструмент, помощь напарника
    disadvantage: bool = False       # спешка, шум, хромота, темнота
    edge_reason: str | None = None   # одно короткое слово или фраза: почему
    high_stakes: bool = False        # на кону что-то серьёзное: только тогда натуральная 1 бьёт больно
    pure_d20: bool = False           # чистый d20 без характеристики
    needs_roll: bool = True          # false: затея пустяковая и удаётся без броска (сервер разрешает только для свободных затей)
    leverage: bool = False           # у героя есть рычаг на пленного: нож у горла, деньги, друг пленного
    leverage_reason: str | None = None
    capture: bool = False            # «пленить»: атака, которая оставляет врага живым
    check_kind: str | None = None    # вид проверки для даров и слабостей: combat, stealth, search, social, lore, water, ...
    resources_required: list[str] = Field(default_factory=list)
    uses_ability: str | None = None
    trigger_condition: str | None = None
    requires_move_to: str | None = None
    side_action: InterpreterSideAction | None = None
    free_actions: list[str] = Field(default_factory=list)
    needs_consent_from: list[str] = Field(default_factory=list)
    needs_clarification: bool = False
    clarifying_question: str | None = None
    is_possible: bool = True
    rejection_reason: str | None = None
    alternative: str | None = None

    @field_validator("check_kind")
    @classmethod
    def _known_kind(cls, v: str | None) -> str | None:
        """Неизвестный вид проверки не ошибка разбора: он просто не даёт даров и слабостей."""
        return v if v in CHECK_KINDS else None


class BatchParse(BaseModel):
    """Запрос ИИ №1: разбор заявок всех игроков хода одним ответом."""
    actions: list[InterpreterResponse]


class ItemProposal(BaseModel):
    """Предмет, который ИИ предлагает выдать герою. Тип и числа проверяет и ограничивает сервер."""
    hero_id: str
    name: str
    kind: str
    attack: int | None = None            # только оружие
    heal_hp: int | None = None           # только лекарство
    side_effect: str | None = None       # у лекарства обязателен (раздел 8)
    note: str | None = None


class TurnNarration(BaseModel):
    """Запрос ИИ №2: общий рассказ для Стола, по блоку на каждого игрока и предметы."""
    public: str = ""
    blocks: dict[str, str] = Field(default_factory=dict)
    items: list[ItemProposal] = Field(default_factory=list)
