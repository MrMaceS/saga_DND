"""Способности героев (раздел 7а): чистые правила без БД. Сервер проверяет доступность, цену и «раз за сцену»;
повествовательные эффекты остаются за ИИ, числа (хп, преимущество) применяет сервер сам."""
from typing import Any

from engine import rules

SLOTS = ("gift", "action_ability", "minor_ability", "weakness")
ACTIVE_SLOTS = ("action_ability", "minor_ability")
# виды проверок: по ним пассивные дары и слабости дают преимущество или помеху
CHECK_KINDS = ("combat", "defense", "stealth", "search", "social", "lore", "water", "tracking", "thievery",
               "pursuit", "spirit", "shout", "craft", "traps", "ritual", "movement", "any")
EFFECTS = ("advantage", "disadvantage", "grant_advantage_allies", "damage_x2", "heal", "hp_cost", "narrative",
           "auto_success", "flag", "reroll")           # последние три: расширения для шагов 3 и 5


def empty_state() -> dict[str, Any]:
    """Состояние способностей героя в БД (hero_state.abilities_json)."""
    return {"used": [], "self": {}, "grants": []}


def normalized(state: dict[str, Any] | None) -> dict[str, Any]:
    st = empty_state()
    st.update(state or {})
    return st


def ability_of(hero: dict[str, Any], key: str) -> dict[str, Any] | None:
    return hero.get(key) if key in SLOTS else None


def is_activatable(hero: dict[str, Any], key: str) -> bool:
    """Применяются action_ability и minor_ability, а также дар с пометкой usable (лечение «Травницы»)."""
    ab = hero.get(key)
    return bool(ab) and (key in ACTIVE_SLOTS or bool(ab.get("usable")))


def resolve_key(hero: dict[str, Any], name_or_key: str | None) -> str | None:
    """«Ярость», «action_ability» -> ключ применяемой способности героя или None."""
    if not name_or_key:
        return None
    want = name_or_key.strip().lower()
    for key in SLOTS:
        if not is_activatable(hero, key):
            continue
        ab = hero.get(key)
        if ab and want in (key, ab["name"].lower()):
            return key
    return None


def applies(ab: dict[str, Any], kind: str) -> bool:
    kinds = ab.get("applies_to", ["any"])
    return "any" in kinds or kind in kinds


def covers(applies_to: list[str], kind: str) -> bool:
    """Заряд или выдача действует на проверку своего вида; если вид заявки неизвестен («any»), действует на любую."""
    return "any" in applies_to or kind == "any" or kind in applies_to


def effects_of(ab: dict[str, Any]) -> list[str]:
    return [ab["effect"], *ab.get("also", [])]


def passive_edge(hero: dict[str, Any], kind: str) -> tuple[bool, bool, list[str]]:
    """Дар и слабость без условия: преимущество или помеха на проверки своего вида. Условные (`when`) отдаются ИИ."""
    adv = dis = False
    reasons: list[str] = []
    for key in ("gift", "weakness"):
        ab = hero.get(key)
        if not ab or ab.get("when") or ab["effect"] not in ("advantage", "disadvantage") or not applies(ab, kind):
            continue
        if kind == "any":                       # «any» в заявке не значит «на любую проверку»: только явный вид
            continue
        if ab["effect"] == "advantage":
            adv = True
        else:
            dis = True
        reasons.append(ab["name"])
    return adv, dis, reasons


def state_edge(state: dict[str, Any], hero_id: str, kind: str, activating: dict[str, Any] | None = None
               ) -> tuple[bool, bool, list[str]]:
    """Преимущество от способностей: свои заряженные (в том числе та, что применяется сейчас) и выданные союзниками."""
    st = normalized(state)
    adv, reasons = False, []
    own = dict(st["self"])
    if activating:
        for e in effects_of(activating):
            if e == "advantage":
                own.update(advantage=True, source=activating["name"], applies=activating["applies_to"])
    if own.get("advantage") and covers(own.get("applies") or ["any"], kind):
        adv, reasons = True, [own.get("source", "способность")]
    for g in st["grants"]:
        if g.get("to") == hero_id and covers(g["applies_to"], kind):
            adv = True
            reasons.append(g["source_name"])
    dis = bool(st.get("penalty"))
    if dis:
        reasons.append(str(st["penalty"]))
    return adv, dis, list(dict.fromkeys(reasons))


def boost_of(state: dict[str, Any], hero_id: str, kind: str) -> dict[str, bool]:
    """Что способности добавляют после броска: результат на ступень выше, провал с последствием."""
    st = normalized(state)
    mine = covers(st["self"].get("applies") or ["any"], kind)
    boost = {"outcome_up": mine and bool(st["self"].get("outcome_up")),
             "fail_hurts": mine and bool(st["self"].get("fail_hurts")),
             "damage_x2": mine and bool(st["self"].get("damage_x2"))}
    for g in st["grants"]:
        if g.get("to") == hero_id and g.get("outcome_up") and covers(g["applies_to"], kind):
            boost["outcome_up"] = True
    return boost


def apply_boost(outcome: rules.Outcome, boost: dict[str, bool]) -> rules.Outcome:
    return rules.step_up(outcome) if boost.get("outcome_up") else outcome


def consume_after_check(state: dict[str, Any], hero_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """После проверки героя гаснут его заряды «до конца хода», выданные ему преимущества и побочный эффект.
    До шага 5 (общие ходы) «ход» героя равен одной его проверке. Возвращает новое состояние и погашенные выдачи."""
    st = normalized(state)
    spent = [g for g in st["grants"] if g.get("to") == hero_id]
    st["grants"] = [g for g in st["grants"] if g.get("to") != hero_id]
    st.pop("penalty", None)
    if st["self"].get("until", "next_check") == "next_check":
        st["self"] = {k: v for k, v in st["self"].items() if k == "flags"}
    return st, spent


TURN_FLAGS = ("enemy_skips_attack", "taunt")     # серверные флаги боя, которые живут один ход


def end_of_turn(state: dict[str, Any]) -> dict[str, Any]:
    """Конец хода: гаснут выданные преимущества, заряды «до конца хода» и ходовые флаги боя."""
    st = normalized(state)
    st["grants"] = []
    if st["self"].get("until") != "scene":
        flags = {k: v for k, v in st["self"].get("flags", {}).items() if k not in TURN_FLAGS}
        st["self"] = {"flags": flags} if flags else {}
    return st


def needs_target(ab: dict[str, Any]) -> bool:
    return ab["effect"] == "grant_advantage_allies" and ab.get("target") == "one_ally"


def activate(hero: dict[str, Any], hero_id: str, key: str, states: dict[str, dict[str, Any]], allies_in_zone: list[str],
             target_hero: str | None = None) -> dict[str, Any]:
    """Применяет способность к состояниям героев (изменяет `states`). Возвращает цену, лечение и текст для ленты.
    Повествовательные эффекты ничего не меняют: их описывает ИИ в рамках написанного."""
    ab = hero[key]
    me = states[hero_id] = normalized(states.get(hero_id))
    if ab.get("once_per") == "scene":
        me["used"].append(key)
    out: dict[str, Any] = {"hp_cost": int(ab.get("cost_hp", 0)), "heal": None, "text": ab["text"], "name": ab["name"]}
    effects = effects_of(ab)
    until = "scene" if ab.get("duration") == "scene" else "next_check"
    if {"advantage", "outcome_up", "fail_hurts", "damage_x2"} & set(effects):
        me["self"].update(source=ab["name"], applies=ab["applies_to"], until=until)
    if "advantage" in effects:
        me["self"]["advantage"] = True
    if "outcome_up" in effects:
        me["self"].update(outcome_up=True, until=until)
    if "fail_hurts" in effects:
        me["self"].update(fail_hurts=True, until=until)
    if "damage_x2" in effects:
        me["self"].update(damage_x2=True, until=until)
    if ab["effect"] == "flag":
        me["self"].setdefault("flags", {})[ab["flag"]] = True
    if ab["effect"] == "reroll":                  # «Руна судьбы»: перебросит первый провал в этом ходу
        me["self"].update(reroll=True, source=ab["name"], until="turn")
    if ab["effect"] == "grant_advantage_allies":
        targets = [target_hero] if ab.get("target") == "one_ally" else [a for a in allies_in_zone if a != hero_id]
        for t in targets:
            st = states[t] = normalized(states.get(t))
            st["grants"].append({"to": t, "source": hero_id, "source_name": ab["name"], "applies_to": ab["applies_to"],
                                 "outcome_up": "outcome_up" in effects,
                                 "on_fail_cost_hp": int(ab.get("on_ally_fail_cost_hp", 0))})
        out["targets"] = targets
    if ab["effect"] == "heal":
        target = target_hero or hero_id
        out["heal"] = (target, int(ab["heal_hp"]))
        if ab.get("side_effect") == "disadvantage_next":
            states[target] = normalized(states.get(target))
            states[target]["penalty"] = "побочный эффект лекарства"
    return out


def activation_error(hero: dict[str, Any], state: dict[str, Any], key: str, hp: int, *, has_fire: bool = True) -> str | None:
    """Почему способность сейчас недоступна, или None. Цена в хп не должна убить героя."""
    ab = ability_of(hero, key)
    if ab is None or not is_activatable(hero, key):
        return "У героя нет такой способности."
    st = normalized(state)
    if ab.get("once_per") == "scene" and key in st["used"]:
        return f"«{ab['name']}» уже использована в этой сцене."
    if ab.get("cost_hp", 0) and hp <= ab["cost_hp"]:
        return f"Не хватит сил на «{ab['name']}»: цена {ab['cost_hp']} хп."
    if ab.get("requires") == "fire" and not has_fire:
        return f"Для «{ab['name']}» нужен огонь или горн."
    return None


def summary_for_ai(hero: dict[str, Any], state: dict[str, Any], hp: int) -> list[dict[str, Any]]:
    """Короткое описание способностей героя для запроса ИИ №1 (имена, тексты, доступность)."""
    st = normalized(state)
    out = []
    for key in SLOTS:
        ab = hero.get(key)
        if not ab:
            continue
        item: dict[str, Any] = {"key": key, "name": ab["name"], "text": ab["text"], "effect": ab["effect"]}
        if is_activatable(hero, key):
            item["available"] = activation_error(hero, st, key, hp) is None
            if ab.get("cost_hp"):
                item["cost_hp"] = ab["cost_hp"]
            if ab.get("once_per"):
                item["once_per"] = ab["once_per"]
        if ab.get("when"):
            item["when"] = ab["when"]
        out.append(item)
    return out
