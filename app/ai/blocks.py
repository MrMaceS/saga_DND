"""Проверка ответа ИИ по блокам (раздел 12): испорченный блок заменяется шаблоном только у одного игрока."""
import re
from collections.abc import Sequence

BANNED_WORDS = ("движок", "бросок", "кубик", "сложность", "характеристик")   # раздел 13: технические слова запрещены
MAX_BLOCK = 420
MAX_PUBLIC = 700
SHINGLE = 5                    # столько слов подряд из чужой тайны в блоке считаются утечкой
_WORDS = re.compile(r"[\wё]+", re.I)


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORDS.findall(text)]


def _stems(text: str) -> set[str]:
    """Основы слов (первые пять букв слов от четырёх букв): ловят пересказ с другим порядком и падежами."""
    return {w[:5] for w in _words(text) if len(w) >= 4}


def leaks(text: str, private_lines: Sequence[str]) -> bool:
    """Пересказывает ли текст чужие личные находки: пять слов подряд, вся короткая строка или те же основные слова
    (не меньше трёх и не меньше 60% основ строки) в другом порядке."""
    body = _words(text)
    joined = " ".join(body)
    body_stems = _stems(text)
    for line in private_lines:
        words = _words(line)
        if len(words) < 3:
            continue
        if len(words) < SHINGLE and " ".join(words) in joined:
            return True
        for i in range(len(words) - SHINGLE + 1):
            if " ".join(words[i:i + SHINGLE]) in joined:
                return True
        stems = _stems(line)
        hits = len(stems & body_stems)
        if len(stems) >= 3 and hits >= max(3, -(-len(stems) * 3 // 5)):
            return True
    return False


def check_text(text: str, *, limit: int) -> str | None:
    """Общие проверки: непусто, не длиннее предела, без технических слов."""
    if not isinstance(text, str) or not text.strip():
        return "пустой текст"
    if len(text) > limit:
        return "слишком длинный текст"
    low = text.lower()
    bad = [w for w in BANNED_WORDS if w in low]
    return f"запрещённые слова: {bad}" if bad else None


def check_block(text: str, others_private: Sequence[str]) -> str | None:
    """Блок одного игрока: общие проверки и не цитирует личные находки других героев."""
    problem = check_text(text, limit=MAX_BLOCK)
    if problem:
        return problem
    return "блок пересказывает чужую находку" if leaks(text, others_private) else None


def check_public(text: str, all_private: Sequence[str]) -> str | None:
    """Общий рассказ для Стола: не содержит ничьих личных находок."""
    problem = check_text(text, limit=MAX_PUBLIC)
    if problem:
        return problem
    return "общий рассказ раскрывает личную находку" if leaks(text, all_private) else None
