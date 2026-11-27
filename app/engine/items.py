"""Предметы от ИИ (раздел 10, шаг 6): сервер проверяет тип и числа. Запрещены предметы, убивающие с одного удара,
и предметы, раскрывающие сюжет; лекарства 10-30 хп всегда с побочным эффектом (раздел 8)."""
import re
from collections.abc import Sequence
from typing import Any

from engine import rules

ITEM_KINDS = ("tool", "weapon", "armor", "medicine", "trinket")
MAX_AI_ATTACK = 14           # даже двойной удар Ярости (x2) слабее самого слабого врага (30 хп)
HEAL_MIN, HEAL_MAX = 10, 30
MAX_NAME = 40
MAX_NOTE = 120
LETHAL = re.compile(r"(убива\w*|смертельн\w*|насмерть|мгновенн\w*\s+смерт\w*|одним\s+ударом|без\s+промаха)", re.I)
SPOILER_WORD_MIN = 6         # слова сюжетных тайн от 6 букв; два совпадения в тексте предмета это раскрытие сюжета
SPOILER_HITS = 2
_WORD = re.compile(r"[а-яёa-z]{%d,}" % SPOILER_WORD_MIN, re.I)


def significant_words(texts: Sequence[str]) -> set[str]:
    return {w.lower() for t in texts for w in _WORD.findall(t)}


def validate_item(proposal: dict[str, Any], *, hero_ids: Sequence[str], inventory: Sequence[str],
                  hidden_texts: Sequence[str], banned_words: Sequence[str],
                  secret_names: Sequence[str] = ()) -> tuple[dict[str, Any] | None, str | None]:
    """(нормализованный предмет, None) или (None, причина отказа). Лишние поля отбрасываются, числа ограничиваются отказом."""
    hero = proposal.get("hero_id")
    if hero not in hero_ids:
        return None, "неизвестный герой"
    name = " ".join(str(proposal.get("name") or "").split())
    if not 2 <= len(name) <= MAX_NAME:
        return None, "название должно быть от 2 до 40 знаков"
    kind = proposal.get("kind")
    if kind not in ITEM_KINDS:
        return None, f"неизвестный тип предмета: {kind!r}"
    note = " ".join(str(proposal.get("note") or "").split())[:MAX_NOTE]
    text = f"{name} {note}".lower()
    if any(w in text for w in banned_words):
        return None, "запрещённые слова в тексте предмета"
    if LETHAL.search(text):
        return None, "предмет убивает с одного удара"
    mine = significant_words([text])
    if any(len(significant_words([t]) & mine) >= SPOILER_HITS for t in hidden_texts):      # две слова одной тайны
        return None, "предмет раскрывает сюжет"
    if any(n.lower() in text for n in secret_names):
        return None, "в тексте предмета названо тайное имя"
    if any(i.strip().lower() == name.lower() for i in inventory):
        return None, "такой предмет у героя уже есть"
    item: dict[str, Any] = {"hero_id": hero, "name": name, "kind": kind, "note": note,
                            "attack": None, "heal_hp": None, "side_effect": None, "armor": None}
    if kind == "weapon":
        attack = proposal.get("attack")
        if not isinstance(attack, int) or isinstance(attack, bool) or not 1 <= attack <= MAX_AI_ATTACK:
            return None, f"атака оружия должна быть целой от 1 до {MAX_AI_ATTACK}"
        item["attack"] = attack
    elif kind == "medicine":
        heal = proposal.get("heal_hp")
        if not isinstance(heal, int) or isinstance(heal, bool) or not HEAL_MIN <= heal <= HEAL_MAX:
            return None, f"лечение должно быть целым от {HEAL_MIN} до {HEAL_MAX} хп"
        effect = " ".join(str(proposal.get("side_effect") or "").split())[:80]
        if not effect:
            return None, "у лекарства всегда есть побочный эффект"
        item["heal_hp"], item["side_effect"] = heal, effect
    elif kind == "armor":
        item["armor"] = rules.armor_kind(name) or "light"     # тип брони ставит сервер, а не ИИ
    return item, None
