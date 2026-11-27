"""Бой по хп (раздел 7): чистые функции без БД. Урон = атака × доля результата, защита симметрична."""
from typing import Any

from engine import rules

CONDITIONS = ((0.75, "цел"), (0.4, "ранен"), (0.2, "тяжело ранен"))   # доли от максимума хп, для публичного вида


def condition_of(hp: int, hp_max: int) -> str:
    """Публичное состояние врага словами, без чисел хп."""
    if hp <= 0:
        return "повержен"
    ratio = hp / hp_max
    for edge, word in CONDITIONS:
        if ratio > edge:
            return word
    return "при последнем издыхании"


def hp_percent(hp: int, hp_max: int) -> int:
    """Доля хп врага для полоски на экране (числа хп скрыты): 0-100."""
    return max(0, min(100, round(100 * hp / hp_max))) if hp_max > 0 else 0


def hit_enemy(state: dict[str, Any], damage: int, capture: bool = False) -> list[str]:
    """Наносит урон врагу (меняет его состояние). «Пленить» не убивает: хп не падает ниже 1.
    На 20% хп и меньше враг сдаётся и становится пленным (его можно допросить)."""
    effects = [f"enemy hit: -{damage}"]
    new_hp = state["hp"] - damage
    if capture:
        new_hp = max(1, new_hp)
    state["hp"] = max(0, new_hp)
    if state["hp"] == 0:
        state["state"] = "defeated"
        effects.append("enemy defeated")
    elif rules.surrenders(state["hp"], state["hp_max"]):
        state["state"] = "captive"
        effects.append("enemy surrenders")
    return effects


def can_retaliate(state: dict[str, Any]) -> bool:
    """Бьёт в ответ только враг на ногах: не повержен и не сдался."""
    return state.get("state") not in ("defeated", "captive") and state.get("hp", 0) > 0
