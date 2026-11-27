"""Эталонная реализация базовых правил «Саги Мьёльнира».

Чистые функции без ввода-вывода: кубик, состояние и сеть передаются снаружи.
Константы вынесены наверх, чтобы баланс правился в одном месте.
Число игроков НЕ участвует ни в одной формуле сложности (это правило игры).
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Sequence

# ---------------------------------------------------------------- константы

# Хп и атака (раздел 7): у героя 100 хп, у босса 250; без оружия атака 8.
HERO_HP = 100
BOSS_HP = 250
UNARMED_ATTACK = 8
HEAVY_ARMOR_WORDS = ("доспех", "кольчуг", "латы", "панцир", "бронь")   # запасной вариант для старых предметов

# Шкала результата (GAMEPLAY_VISION, раздел 3): считается по сумме d20 и характеристики.
SCALE_FAIL_MAX = 3          # 1-3 провал
SCALE_QUARTER_MAX = 6       # 4-6 четверть ответа
SCALE_HALF_MAX = 9          # 7-9 половина
SCALE_THREE_QUARTERS_MAX = 12   # 10-12 три четверти; 13 и больше полный ответ

# Сложность выражается только преимуществом и помехой. Бывшие числовые теги сведены к ним.
ADVANTAGE_TAGS = {"prepared": "подготовка", "careful": "осторожность", "tool": "инструмент",
                  "with_partner": "помощь напарника"}
DISADVANTAGE_TAGS = {"rushed": "спешка", "noisy": "шум", "dark": "темнота", "no_light": "темнота",
                     "fog": "туман", "alone": "в одиночку"}

MAX_OCCUPIED_LOCATIONS = 5
MAX_INFO_LEVEL = 3


# Правила голосования: кто решает.
SETTING_VOTE_RULE = {
    "reader": "majority", "ambience": "majority", "cruelty": "unanimous",
    "save_and_exit": "unanimous", "skip_cutscene": "majority",
}

AUTO_READY_STATUSES = {"downed", "unconscious", "ai", "away"}   # downed в БД значит «погиб»

# Состояния врага, при которых возможен допрос (captive — исходное правило).
INTERROGATABLE_STATES = {"captive", "captured", "restrained", "defeated", "prisoner"}


# ------------------------------------------------------------ проверка d20
class Outcome(str, Enum):
    """Исход по шкале (раздел 3 спецификации). Значение строки уходит в БД, сценарии и на экраны."""
    CRITICAL_FAIL = "critical_fail"      # натуральная 1: всегда провал
    FAIL = "fail"                        # 1-3
    QUARTER = "quarter"                  # 4-6: четверть ответа
    HALF = "half"                        # 7-9
    THREE_QUARTERS = "three_quarters"    # 10-12
    FULL = "full"                        # 13 и больше или натуральная 20




SHARE = {Outcome.CRITICAL_FAIL: 0.0, Outcome.FAIL: 0.0, Outcome.QUARTER: 0.25, Outcome.HALF: 0.5,
         Outcome.THREE_QUARTERS: 0.75, Outcome.FULL: 1.0}
SUCCESSES = (Outcome.QUARTER, Outcome.HALF, Outcome.THREE_QUARTERS, Outcome.FULL)
FAILURES = (Outcome.CRITICAL_FAIL, Outcome.FAIL)
ADVANTAGE, DISADVANTAGE = "advantage", "disadvantage"


def _check_d20(natural: int) -> None:
    if not 1 <= natural <= 20:
        raise ValueError(f"d20 вне диапазона: {natural}")


def score_outcome(natural: int, total: int) -> Outcome:
    """Исход по шкале. natural: кубик, который засчитан; total: он же плюс характеристика (и ранения)."""
    _check_d20(natural)
    if natural == 1:
        return Outcome.CRITICAL_FAIL
    if natural == 20:
        return Outcome.FULL
    if total <= SCALE_FAIL_MAX:
        return Outcome.FAIL
    if total <= SCALE_QUARTER_MAX:
        return Outcome.QUARTER
    if total <= SCALE_HALF_MAX:
        return Outcome.HALF
    if total <= SCALE_THREE_QUARTERS_MAX:
        return Outcome.THREE_QUARTERS
    return Outcome.FULL


def share_of(outcome: Outcome | str) -> float:
    """Доля ответа или урона: 0, 0.25, 0.5, 0.75, 1."""
    return SHARE[Outcome(outcome)]


def is_success(outcome: Outcome | str) -> bool:
    return Outcome(outcome) in SUCCESSES


def resolve_mode(advantage: bool, disadvantage: bool) -> str | None:
    """Преимущество и помеха гасят друг друга: при обоих бросается один кубик."""
    if advantage and not disadvantage:
        return ADVANTAGE
    if disadvantage and not advantage:
        return DISADVANTAGE
    return None


def pick_die(dice: Sequence[int], mode: str | None) -> int:
    """Какой из кубиков засчитан: лучший при преимуществе, худший при помехе, единственный без них."""
    if not dice:
        raise ValueError("нет кубиков")
    for d in dice:
        _check_d20(d)
    if mode == ADVANTAGE:
        return max(dice)
    if mode == DISADVANTAGE:
        return min(dice)
    return dice[0]


def edge_from_tags(tags: Sequence[str]) -> tuple[bool, bool, list[str]]:
    """Старые теги сложности -> (есть преимущество, есть помеха, причины словами). Неизвестные теги игнорируются."""
    adv = [ADVANTAGE_TAGS[t] for t in dict.fromkeys(tags) if t in ADVANTAGE_TAGS]
    dis = [DISADVANTAGE_TAGS[t] for t in dict.fromkeys(tags) if t in DISADVANTAGE_TAGS]
    return bool(adv), bool(dis), list(dict.fromkeys(adv + dis))


def hero_attack(weapon: str | None, base_attack: int, inventory: Sequence[str], found: Sequence[int] = ()) -> int:
    """Атака героя: лучшее из его оружия (пока оно в инвентаре, иначе кулаки 8) и найденного оружия от ИИ (found)."""
    own = int(base_attack) if weapon and any(i.strip().lower() == weapon.strip().lower() for i in inventory) \
        else UNARMED_ATTACK
    return max([own, *found])


def armor_kind(item: str | dict | None) -> str | None:
    """Тип брони предмета: 'heavy', 'light' или None. У предметов от ИИ тип ставит сервер (поле armor);
    у старых предметов без поля работает запасной вариант по ключевым словам (тяжёлая броня даёт помеху всех действий)."""
    if isinstance(item, dict):
        if item.get("armor") in ("heavy", "light"):
            return item["armor"]
        item = item.get("name")
    if not item:
        return None
    name = str(item).lower()
    return "heavy" if any(w in name for w in HEAVY_ARMOR_WORDS) else None


def step_up(outcome: "Outcome | str") -> "Outcome":
    """Результат на одну ступень шкалы выше (способности «+4»). Натуральная 1 остаётся провалом."""
    out = Outcome(outcome)
    order = [Outcome.FAIL, Outcome.QUARTER, Outcome.HALF, Outcome.THREE_QUARTERS, Outcome.FULL]
    if out == Outcome.CRITICAL_FAIL or out == Outcome.FULL:
        return out
    return order[order.index(out) + 1]


def levels_revealed(share: float, total_levels: int) -> int:
    """Сколько уровней знания раскрыть: round(доля × число уровней), минимум один при любом успехе."""
    if share <= 0 or total_levels <= 0:
        return 0
    return max(1, min(total_levels, int(share * total_levels + 0.5)))






# ------------------------------------------------------------------ раны


class BodyPart(str, Enum):
    HEAD = "head"
    TORSO = "torso"
    ARM = "arm"
    LEG = "leg"














# ------------------------------------------------------------------ раны и бой (раздел 7)
class Severity(str, Enum):
    LIGHT = "light"
    HEAVY = "heavy"          # тяжёлая рана кровоточит


# Пороги ран в разделе 7 не заданы: настроены симулятором баланса (tools/balance_sim.py) вместе с атаками врагов.
WOUND_MIN_DAMAGE = 20
HEAVY_WOUND_MIN_DAMAGE = 40
BLEED_PER_ACTION = 5            # раздел 7: кровотечение -5 хп за действие
SURRENDER_RATIO = 0.2           # решение заказчика: враг сдаётся при 20% хп и меньше
# нога даёт помеху на движение и прыжки, рука на атаку (раздел 7)
LEG_DISADVANTAGE_KINDS = ("movement", "pursuit")
ARM_DISADVANTAGE_KINDS = ("combat",)


@dataclass(frozen=True)
class Wound:
    severity: Severity
    body_part: BodyPart
    bleeding: bool = False


def damage_dealt(attack: int, share: float) -> int:
    """Урон = атака × доля результата (0, ¼, ½, ¾, 1). Целое число, округление к ближайшему (половина вверх)."""
    if attack < 0 or not 0 <= share <= 1:
        raise ValueError("атака неотрицательна, доля от 0 до 1")
    return int(attack * share + 0.5)


def damage_taken(attack: int, defense_share: float) -> int:
    """Защита симметрична атаке: полный успех уклоняется (0 урона), провал получает полный урон."""
    if not 0 <= defense_share <= 1:
        raise ValueError("доля от 0 до 1")
    return damage_dealt(attack, 1.0 - defense_share)


def wound_severity_for_damage(damage: int) -> Severity | None:
    """Рана от одного удара: слабее порога ран нет, от порога лёгкая, от тяжёлого порога тяжёлая (кровоточит)."""
    if damage >= HEAVY_WOUND_MIN_DAMAGE:
        return Severity.HEAVY
    if damage >= WOUND_MIN_DAMAGE:
        return Severity.LIGHT
    return None


def surrenders(hp: int, hp_max: int) -> bool:
    """Враг сдаётся, пока жив и держится на 20% хп и меньше."""
    return 0 < hp <= hp_max * SURRENDER_RATIO


def wound_disadvantage(wounds: Sequence["Wound"], kind: str) -> list[str]:
    """Причины помехи от ран на проверку своего вида: нога на движение и прыжки, рука на атаку."""
    why: list[str] = []
    if kind in LEG_DISADVANTAGE_KINDS and any(w.body_part == BodyPart.LEG for w in wounds):
        why.append("рана ноги")
    if kind in ARM_DISADVANTAGE_KINDS and any(w.body_part == BodyPart.ARM for w in wounds):
        why.append("рана руки")
    return why


def bleeding_loss(wounds: Sequence["Wound"]) -> int:
    """Потеря хп за одно действие: -5, пока есть хоть одна кровоточащая рана (раны не складываются)."""
    return BLEED_PER_ACTION if any(w.bleeding for w in wounds) else 0


# ------------------------------------------------------------ смерть и воскрешение (раздел 9)
RESURRECT_MIN_SHARE = 0.75      # воскресить: результат ¾ или выше
RESURRECT_HP = 20               # воскресший встаёт с 20 хп
RESURRECT_COST = 10             # воскрешающий получает 10 урона
SPIRIT_MAX_CHARS = 50           # подсказка духа: свободный текст до 50 знаков


def is_dead(hp: int) -> bool:
    return hp <= 0


def resurrection_succeeds(share: float) -> bool:
    return share >= RESURRECT_MIN_SHARE


def can_resurrect(resurrector_hp: int) -> bool:
    """Цена воскрешения не должна убить воскрешающего (допущение шага 4)."""
    return resurrector_hp > RESURRECT_COST


def scene_lost(hps: Sequence[int]) -> bool:
    """Сцена проиграна, когда погибли все герои."""
    return bool(hps) and all(is_dead(h) for h in hps)


def clean_spirit_line(raw: str | None) -> str | None:
    """Реплика духа: пробелы схлопываются; пустая или длиннее 50 знаков не принимается (None)."""
    line = " ".join((raw or "").split())
    return line if 1 <= len(line) <= SPIRIT_MAX_CHARS else None


def bandage_result(share: float) -> str:
    """Перевязка: половина ответа и больше останавливает кровь, полный ответ закрывает рану; меньше ничего не даёт."""
    if share >= 1.0:
        return "healed"
    if share >= 0.5:
        return "stopped"
    return "none"


def body_part_from_d6(d6: int) -> BodyPart:
    """Решение по умолчанию: 1 голова, 2-3 торс, 4-5 рука, 6 нога."""
    if not 1 <= d6 <= 6:
        raise ValueError(f"d6 вне диапазона: {d6}")
    return {1: BodyPart.HEAD, 2: BodyPart.TORSO, 3: BodyPart.TORSO,
            4: BodyPart.ARM, 5: BodyPart.ARM, 6: BodyPart.LEG}[d6]








# ------------------------------------------------------------------- бой














def plan_melee(adjacency: Mapping[str, Sequence[str]], hero_zone: str, target_zone: str) -> str:
    d = zone_distance(adjacency, hero_zone, target_zone)
    if d == 0:
        return "in_zone"
    if d == 1:
        return "needs_move"
    return "impossible"


def interrogation_allowed(enemy_state: str, enemy_zone: str, hero_zone: str) -> bool:
    return enemy_state in INTERROGATABLE_STATES and enemy_zone == hero_zone


# ---------------------------------------------------------------- лечение






# ----------------------------------------------------------------- часы
def clock_stage(filled: int, segments: int) -> str:
    if filled * 3 < segments:
        return "quiet"
    if filled * 3 < 2 * segments:
        return "uneasy"
    return "near_doom"


def clock_view(location_active: bool, info_level: int, filled: int, segments: int) -> dict:
    """Что видит Стол: ничего, безымянное кольцо с тремя стадиями или часы с цифрами."""
    if not location_active or info_level <= 0:
        return {"visible": False}
    if info_level == 1:
        return {"visible": True, "named": False, "stage": clock_stage(filled, segments)}
    return {"visible": True, "named": True, "filled": filled, "segments": segments}


def tick_clocks(clocks: Sequence[dict], active_locations: set[str]) -> tuple[list[dict], list[str]]:
    """Конец раунда: часы активных локаций продвигаются на 1. Возвращает новые часы и id заполнившихся сейчас."""
    out, newly_full = [], []
    for c in clocks:
        c = dict(c)
        if (c["location"] in active_locations and not c.get("resolved", False)
                and c["filled"] < c["segments"]):
            c["filled"] += 1
            if c["filled"] == c["segments"]:
                newly_full.append(c["id"])
        out.append(c)
    return out, newly_full


# ---------------------------------------------------- зоны и связь
def zone_distance(adjacency: Mapping[str, Sequence[str]], a: str, b: str) -> int | None:
    if a == b:
        return 0
    seen, queue = {a}, deque([(a, 0)])
    while queue:
        zone, d = queue.popleft()
        for nxt in adjacency.get(zone, ()):
            if nxt == b:
                return d + 1
            if nxt not in seen:
                seen.add(nxt)
                queue.append((nxt, d + 1))
    return None


def can_whisper(zone_a: str, zone_b: str) -> bool:
    return zone_a == zone_b


def shout_disadvantage(distance: int, noisy_or_night: bool) -> bool:
    """Окрик в другую зону: помеха при расстоянии от двух зон, ночью или в шуме."""
    if distance < 1:
        raise ValueError("окрик нужен только для другой зоны")
    return distance >= 2 or noisy_or_night


def can_open_location(occupied: set[str], target: str, leaving_last: bool = False) -> bool:
    if target in occupied or len(occupied) < MAX_OCCUPIED_LOCATIONS:
        return True
    return leaving_last


# ------------------------------------------------ согласие и голосования
def consent_status(required: Sequence[str], responses: Mapping[str, str]) -> str:
    if any(responses.get(h) == "decline" for h in required):
        return "declined"
    if all(responses.get(h) == "accept" for h in required):
        return "confirmed"
    return "pending"


def all_ready(statuses: Mapping[str, str]) -> bool:
    if not statuses:
        return False
    return all(s == "turn_ended" or s in AUTO_READY_STATUSES for s in statuses.values())


def vote_passes(kind: str, votes: Mapping[str, bool], total_players: int) -> bool | None:
    yes = sum(1 for v in votes.values() if v)
    no = sum(1 for v in votes.values() if not v)
    if kind == "unanimous":
        if no:
            return False
        return True if yes == total_players else None
    if kind == "majority":
        if yes * 2 > total_players:
            return True
        if no * 2 >= total_players:
            return False
        return None
    raise ValueError(f"неизвестный тип голосования: {kind}")


# --------------------------------------------- знание, туман, подсказки
def visible_facts(facts: Sequence[dict], hero_id: str) -> list[dict]:
    return [f for f in facts if hero_id in f["known_by"]]


def share_fact(fact: dict, sender: str, recipients: Sequence[str], zones: Mapping[str, str]) -> dict:
    """Поделиться можно только с теми, кто в одной зоне с отправителем, и только тем, что знаешь сам."""
    if sender not in fact["known_by"]:
        raise ValueError("отправитель не знает этот факт")
    for r in recipients:
        if zones.get(r) != zones.get(sender):
            raise ValueError(f"{r} не в одной зоне с отправителем")
    new = dict(fact)
    new["known_by"] = sorted(set(fact["known_by"]) | set(recipients))
    return new


def raise_level(current: int, new: int, cap: int = MAX_INFO_LEVEL) -> int:
    """Знание не забывается: уровень только растёт."""
    return min(max(current, new), cap)


def location_state(visited: bool, scouted_level: int, rumored: bool) -> str:
    if visited:
        return "visited"
    if scouted_level >= 1:
        return "scouted"
    if rumored:
        return "rumor"
    return "unknown"


def build_chips(tasks: Sequence[dict], hero_id: str, simple_pool: Sequence[str],
                rotation: int = 0, max_story: int = 3) -> dict:
    """Подсказки только из того, что герой знает, его словами. Неизвестное в подсказки не попадает."""
    known = [t for t in tasks if hero_id in t["known_by"] and t["level"] >= 1
             and t["level"] in t["phrases"]]
    known.sort(key=lambda t: t.get("updated_round", 0), reverse=True)
    story = [t["phrases"][t["level"]] for t in known[:max_story]]
    simple = simple_pool[rotation % len(simple_pool)] if simple_pool else None
    return {"story": story, "simple": simple}


# ============================================================ Free-Flow (надстройка)
# Функции ниже добавлены рефакторингом Free-Flow. Они опираются на эталонные
# roll_outcome / compute_difficulty и не меняют исходных правил.











def interrogation_edge(method: str, has_leverage: bool = False) -> tuple[bool, bool, list[str]]:
    """Допрос: рычаг (улика) даёт преимущество, пытка шумная и даёт помеху.
    Уговор и сделка отдельной сложности больше не имеют (она выражается только преимуществом и помехой)."""
    tags: list[str] = []
    if has_leverage:
        tags.append("prepared")
    if method == "torture":
        tags.append("noisy")
    return edge_from_tags(tags)


# Статус «ждёт броска» хранится как awaiting_confirmation: он уже разрешён CHECK-ограничением схемы,
# поэтому старые базы не нужно мигрировать.
TURN_AWAITING_ROLL = "awaiting_confirmation"


def can_act(turn_status: str | None) -> bool:
    """Free-Flow: действовать может любой, кроме выбывших и уже бросающих кубик."""
    return turn_status not in {"downed", "unconscious", "awaiting_confirmation"}
