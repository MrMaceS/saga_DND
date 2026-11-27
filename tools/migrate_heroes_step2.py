"""Разовая миграция data/heroes.json на шаге 2: хп, оружие и атака, способности на языке новой системы.
Печатает таблицу для docs/HERO_ABILITIES.md. Повторный запуск безопасен (старые тексты берутся из docs, если они там есть)."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
P = ROOT / "data" / "heroes.json"
data = json.loads(P.read_text(encoding="utf-8"))

# герой -> (оружие из start_items или None, атака)
WEAPONS = {
    "ragnar": ("меч", 16), "astrid": ("топор", 20), "eirik": ("молот", 18), "sigrid": ("кинжал", 14),
    "torvald": ("абордажный крюк", 15), "bjorn": ("лук", 16), "halldora": ("копьё", 15),
    "gunnhild": ("руническая палка", 10), "leif": ("нож", 10), "vald": (None, 8), "helga": (None, 8),
}


def ab(name, text, effect, applies_to=("any",), cost_hp=0, once_per=None, **extra):
    d = {"name": name, "text": text, "effect": effect, "applies_to": list(applies_to), "cost_hp": cost_hp}
    if once_per:
        d["once_per"] = once_per
    d.update(extra)
    return d


# effect: advantage | disadvantage | grant_advantage_allies | damage_x2 | heal | hp_cost | narrative
#         и расширения: auto_success, flag (серверный флаг для боя), reroll
NEW = {
    "ragnar": {
        "gift": ab("Голос вождя", "Окрик в соседнюю зону слышен полностью, без проверки.", "auto_success", ["shout"]),
        "action_ability": ab("Строй клана", "Все союзники в зоне получают преимущество на проверки до конца хода. Сам Рагнар не проверяет.",
                             "grant_advantage_allies", ["any"], duration="turn", needs_roll=False, target="allies_in_zone",
                             on_ally_fail_cost_hp=10),
        "minor_ability": ab("Приказ", "Один союзник в зоне получает преимущество на текущую проверку.",
                            "grant_advantage_allies", ["any"], once_per="scene", target="one_ally", needs_roll=False,
                            on_ally_fail_cost_hp=10),
        "weakness": ab("Гордыня", "Если проверка по его приказу провалена, Рагнар теряет 10 хп.", "hp_cost", ["any"], 10,
                       trigger="ordered_check_failed"),
    },
    "astrid": {
        "gift": ab("Закалка", "Первое ранение за сцену не даёт помех.", "flag", ["combat"], flag="first_wound_free"),
        "action_ability": ab("Ярость", "До конца хода преимущество на боевые проверки, результат на ступень выше, урон ×2. Цена: −10 хп.",
                             "damage_x2", ["combat"], 10, duration="turn", also=["advantage", "outcome_up"]),
        "minor_ability": ab("Боевой рёв", "Один враг в зоне колеблется и пропускает атаку этого хода.", "flag", ["combat"],
                            once_per="scene", needs_roll=False, flag="enemy_skips_attack"),
        "weakness": ab("Кровавая пелена", "После Ярости проверка Духа; если результат ниже ½, диктор ставит союзника в зону удара, решает игрок.",
                       "narrative", ["spirit"], trigger="after_action_ability"),
    },
    "eirik": {
        "gift": ab("Мастеровой", "Ремонт и улучшения стоят вдвое меньше; его снаряжение не ломается.", "flag", ["craft"],
                   flag="gear_unbreakable"),
        "action_ability": ab("Кузнечная печать", "Нужен огонь или горн. Предмет или постройка получает преимущество на проверки до конца сцены. Цена: −10 хп.",
                             "advantage", ["any"], 10, duration="scene", needs_roll=False, requires="fire"),
        "minor_ability": ab("Укрепить", "Союзник в зоне или постройка принимает один удар без урона.", "flag", ["defense"],
                            once_per="scene", needs_roll=False, flag="absorb_one_hit"),
        "weakness": ab("Медлительность", "Помеха в погоне и скрытности.", "disadvantage", ["pursuit", "stealth"]),
    },
    "sigrid": {
        "gift": ab("Лёгкая поступь", "У врагов нет внезапности против неё; ловушки замечает с преимуществом.", "advantage", ["traps"]),
        "action_ability": ab("Тень ворона", "Раскрывает на один уровень больше по одной задаче в зоне, максимум до уровня 2. Личное знание.",
                             "narrative", ["search"], needs_roll=False),
        "minor_ability": ab("Петля", "Ставит ловушку в зоне; первый враг, вошедший туда, теряет движение.", "flag", ["combat"],
                            once_per="scene", needs_roll=False, flag="snare"),
        "weakness": ab("Тень без укрытия", "В открытом бою помеха. Если её заметили, Дар отключается до конца сцены.",
                       "disadvantage", ["combat"]),
    },
    "vald": {
        "gift": ab("Знаток легенд", "Преимущество на мифы, имена и руны. Диктор даёт одну связь из «книги саги».", "advantage", ["lore"]),
        "action_ability": ab("Песнь памяти", "Союзники в зоне получают преимущество до конца хода, или отношение NPC сдвигается на ступень.",
                             "grant_advantage_allies", ["any"], duration="turn", needs_roll=False, target="allies_in_zone"),
        "minor_ability": ab("Насмешка", "Один враг в зоне переключается на Вальда в этом ходу.", "flag", ["combat"],
                            once_per="scene", needs_roll=False, flag="taunt"),
        "weakness": ab("Слабая душа", "При убийстве или пытке проверка Духа; если результат ниже ½, «Песнь памяти» недоступна до конца сцены.",
                       "narrative", ["spirit"], trigger="kill_or_torture"),
    },
    "gunnhild": {
        "gift": ab("Травница", "Вне боя раз в сцену лечит союзнику или себе 20 хп без проверки; у травы всегда есть побочный эффект (помеха на следующее действие).",
                   "heal", ["any"], once_per="scene", needs_roll=False, heal_hp=20, side_effect="disadvantage_next", usable=True),
        "action_ability": ab("Голос предков", "Задаёт духам один вопрос; ответ правдивый, но неполный (уровень 1). Цена: −10 хп.",
                             "narrative", ["lore"], 10, needs_roll=False),
        "minor_ability": ab("Оберег", "Союзник в зоне получает преимущество на Дух против страха и проклятий.", "grant_advantage_allies",
                            ["spirit"], once_per="scene", target="one_ally", needs_roll=False),
        "weakness": ab("Плата за ритуал", "Ритуалы всегда требуют жертвы, и платит она сама: −10 хп за ритуал.", "hp_cost", ["ritual"], 10,
                       trigger="ritual"),
    },
    "torvald": {
        "gift": ab("Чувство моря", "Преимущество на воде и кораблях; водные часы видит на деление раньше.", "advantage", ["water"]),
        "action_ability": ab("Ва-банк", "Преимущество и результат на ступень выше, но провал всегда с последствием. Решает игрок.",
                             "advantage", ["any"], also=["outcome_up", "fail_hurts"]),
        "minor_ability": ab("Попутный ветер", "Сбрасывает деление часов погони или морского пути.", "narrative", ["pursuit", "water"],
                            once_per="scene", needs_roll=False),
        "weakness": ab("Азарт", "На действиях с высокой ставкой диктор предлагает ва-банк; добычу он упускать не любит.",
                       "narrative", ["any"]),
    },
    "bjorn": {
        "gift": ab("Следопыт", "Преимущество на следы и добычу.", "advantage", ["tracking"]),
        "action_ability": ab("Засада", "Готовит ловушку в зоне; первый вошедший враг получает удар с преимуществом и результатом на ступень выше, без ответа.",
                             "flag", ["combat"], needs_roll=False, flag="ambush", also=["advantage", "outcome_up"]),
        "minor_ability": ab("Чутьё зверя", "Точно узнаёт, есть ли в зоне засада; если враги её готовили, внезапность у Бьорна.",
                            "narrative", ["search"], once_per="scene", needs_roll=False),
        "weakness": ab("Не любит стены", "В постройках и на Тинге помеха на социальные проверки.", "disadvantage", ["social"],
                       when="в постройке или на Тинге"),
    },
    "leif": {
        "gift": ab("Ловкие руки", "Преимущество на взлом, карманные кражи и подмену.", "advantage", ["thievery"]),
        "action_ability": ab("Подмена", "Тайно меняет предмет в зоне на похожий или крадёт его.", "narrative", ["thievery"], needs_roll=False),
        "minor_ability": ab("Горсть золы", "Выходит из боя без последствий или даёт союзнику выйти.", "flag", ["combat"],
                            once_per="scene", needs_roll=False, flag="leave_combat"),
        "weakness": ab("Репутация", "NPC враждебнее на ступень; пропажи подозревают на него первым.", "narrative", ["social"]),
    },
    "helga": {
        "gift": ab("Видящая", "В начале главы получает пророческий сон: один правдивый, но туманный намёк.", "narrative", ["any"],
                   needs_roll=False),
        "action_ability": ab("Прочесть руны", "Спрашивает диктора о риске одного выбранного действия. Диктор называет риск (низкий, средний, высокий) и один возможный исход.",
                             "narrative", ["any"], needs_roll=False),
        "minor_ability": ab("Руна судьбы", "Перебрасывает один провал любого героя. Цена: −10 хп.", "reroll", ["any"], 10,
                            once_per="scene", needs_roll=False),
        "weakness": ab("Цена слов", "Любой её совет с ценой; диктор называет цену до совета.", "narrative", ["any"]),
    },
    "halldora": {
        "gift": ab("Стена", "В начале хода выбирает одного союзника в зоне. Первый удар по нему идёт по ней, и её защита идёт с преимуществом.",
                   "flag", ["defense"], flag="wall"),
        "action_ability": ab("Стоять насмерть", "Весь ход союзники в зоне защищаются с преимуществом; она не может покинуть зону. Цена: −10 хп после хода.",
                             "grant_advantage_allies", ["defense"], 10, duration="turn", needs_roll=False, target="allies_in_zone"),
        "minor_ability": ab("Принять удар", "Перехватывает удар, летящий в союзника в той же зоне.", "flag", ["defense"],
                            once_per="scene", needs_roll=False, flag="intercept"),
        "weakness": ab("Не отступает", "Не может по своей воле уйти из боя первой; прикрывая отход, может получить лишнюю угрозу.",
                       "narrative", ["combat"]),
    },
}

# рост героя на языке новой системы (только те пункты, где в тексте были числа или Судьба)
GROWTH_TEXT = {
    "iron_line": "«Строй клана» даёт преимущество и результат на ступень выше",
    "blade_temper": "Печать на оружии даёт преимущество и результат на ступень выше",
    "saga_aloud": "«Песнь памяти» даёт союзникам результат на ступень выше",
    "unstoppable": "Раз за вечер Ярость без цены в хп",
}

old_texts = {}
for h in data["heroes"]:
    hid = h["id"]
    old_texts[hid] = {k: dict(h[k]) for k in ("gift", "action_ability", "minor_ability", "weakness")}
    for k, v in NEW[hid].items():
        if h[k].get("once_per") and "once_per" not in v:
            v["once_per"] = h[k]["once_per"]
        h[k] = v
    weapon, attack = WEAPONS[hid]
    h["hp"] = 100
    h["weapon"] = weapon
    h["attack"] = attack
    items = list(h["start_items"])
    if hid == "leif" and "нож" not in items:
        items.append("нож")
    h["start_items"] = items
    for g in h["growth"]:
        if g["id"] in GROWTH_TEXT:
            g["text"] = GROWTH_TEXT[g["id"]]
    if hid == "halldora":
        h["defense_advantage_item"] = "щит"          # щит даёт преимущество на защиту (раздел 7)

r = data["rules"]
for k in ("fate_start", "inventory_slots"):
    r.pop(k, None)
r["hp_max"] = 100
r["unarmed_attack"] = 8
data["schema_version"] = 2
P.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
(ROOT / "tools" / "_old_ability_texts.json").write_text(json.dumps(old_texts, ensure_ascii=False, indent=2), encoding="utf-8")
print("ok", len(data["heroes"]))
