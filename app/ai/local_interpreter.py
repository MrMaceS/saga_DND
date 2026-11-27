"""Офлайн-интерпретатор свободного текста. Работает по словам сценария (zone_aliases, подсказки задач).

Нужен как запасной режим, когда Gemini недоступен или ключ не задан. Возвращает ту же структуру,
что и ИИ-интерпретатор (InterpreterResponse), и видит только то, что знает герой.
"""
import re
from typing import Any

COMBAT = ("бью", "бить", "ударю", "ударить", "атак", "стреля", "убью", "убить", "рублю", "душу", "пленю", "пленя", "пленить", "оглуш", "взять живым", "сража", "дерусь")
WAIT = ("жду", "ждём", "ждем", "подожд", "ничего не дел", "наблюда", "стою на месте")
INVESTIGATE = ("осмотр", "провер", "обыск", "прислуш", "слуш", "изуч", "ищу", "поищ", "найти", "исслед",
               "загляну", "смотрю", "гляжу", "разгляд", "осматр", "разузна", "выясн")
MOVE = ("иду", "пойду", "иди", "перейд", "вхожу", "зайду", "поднимусь", "спущусь", "бегу", "вернусь", "возвращ", "иду")
SHOUT = ("кричу", "крикну", "окрик", "ору", "зову", "позову", "позвать", "кричать")
WHISPER = ("шепч", "шепн", "шепот")
TALK = ("говорю", "скажу", "сказать", "спрошу", "спрашиваю", "отвечаю", "приказываю")
PROPOSE = ("прошу", "попрошу", "предлагаю", "пойдём", "пойдем", "давай", "зову", "позову")
HEAL = ("перевяз", "перевяж", "лечу", "залечу", "вылеч", "бинт", "исцел", "обработ", "останов", "кровь")
USE_ITEM = ("выпиваю", "выпить", "пью", "съедаю", "съесть", "использую", "применяю", "мажу", "принимаю", "глотаю", "выпей")
RESURRECT = ("воскреш", "воскреси", "оживл", "оживи", "верну к жизни", "вернуть к жизни")
INTERROGATE = ("допраш", "допрос", "пытаю", "пытать", "выпытать", "расспрош", "выведаю", "узнаю у")
STRONG = ("толка", "ломаю", "сломаю", "поднима", "тащу", "волоку", "выбива", "подниму", "тяну")
NIMBLE = ("прыга", "лезу", "залез", "краду", "прячусь", "спрячусь", "обойду", "готов", "подкра", "ловк")
SPIRITUAL = ("убежд", "угрож", "молю", "пою", "спою", "ритуал", "заклин", "ободр", "вдохнов", "обману")
ITEM = ("использую", "беру", "зажигаю", "поджигаю", "бросаю", "достаю", "привязываю")
CAREFUL = ("осторожн", "тихо", "незаметн", "аккуратн", "крадусь")
RUSHED = ("быстро", "бегом", "спешу", "срочно")

SIMPLE_SUGGESTIONS = ["Осмотреться", "Прислушаться", "Подождать"]


def _has(text: str, stems: tuple[str, ...]) -> bool:
    return any(s in text for s in stems)


def _stem(word: str) -> str:
    word = word.lower().strip()
    return word[:-1] if len(word) > 4 else word


def _mentions(text: str, words: list[str]) -> bool:
    tokens = re.findall(r"[а-яёa-z0-9]+", text)
    return any(tok.startswith(_stem(w)) for w in words if w for tok in tokens)


def _result(hero_id: str, action_type: str, intent: str, stat: str, **extra: Any) -> dict[str, Any]:
    base = {
        "hero_id": hero_id, "action_type": action_type, "target_zone": None, "target_task": None,
        "target_hero": None, "target_item": None, "intent": intent, "required_stat": stat,
        "advantage": False, "disadvantage": False, "edge_reason": None, "high_stakes": False, "pure_d20": False,
        "resources_required": [], "uses_ability": None, "trigger_condition": None,
        "requires_move_to": None, "side_action": None, "free_actions": [], "needs_consent_from": [],
        "needs_clarification": False, "clarifying_question": None, "is_possible": True,
        "rejection_reason": None, "alternative": None,
    }
    base.update(extra)
    return base


def _interpret_core(raw_text: str, context: dict[str, Any]) -> dict[str, Any]:
    hero_id = context.get("hero_id", "unknown")
    text = " ".join(raw_text.lower().split())
    current_zone = context.get("current_zone")
    aliases: dict[str, list[str]] = context.get("zone_aliases", {})
    zone_names: dict[str, str] = context.get("zone_names", {})
    tasks: list[dict[str, Any]] = context.get("tasks", [])
    others: list[dict[str, Any]] = context.get("others_in_scene", [])
    items = context.get("items", [])
    item_names = [i if isinstance(i, str) else " ".join(i.get("names", [])) for i in items]

    def clarify(question: str) -> dict[str, Any]:
        sugg = [t["phrases"][t["level"]] for t in tasks
                if t.get("level", 0) >= 1 and t["level"] in t.get("phrases", {})][:3] + SIMPLE_SUGGESTIONS[:1]
        return _result(hero_id, "wait", raw_text, "wits", needs_clarification=True,
                       clarifying_question=question, alternative=sugg[0] if sugg else None)

    if not text:
        return clarify("Что делает герой?")

    enemies = context.get("enemies", [])
    captives = context.get("captives", [])
    enemy = next((e["id"] for e in enemies if _mentions(text, [e["id"], e.get("kind", "")])), None)
    if _has(text, INTERROGATE) and captives:
        target = next((c["id"] for c in captives if _mentions(text, [c["id"], *c.get("names", [])])), captives[0]["id"])
        method = "torture" if _has(text, ("пытаю", "пытать", "выпытать")) else "persuade"
        return _result(hero_id, "interrogate", raw_text, "spirit", target_enemy=target,
                       interrogation_method=method)
    if _has(text, USE_ITEM):
        item = next((n for n in context.get("items", []) if n.lower() in text), None)
        if item:
            others = context.get("others_in_scene", [])
            target = next((o["id"] for o in others if _mentions(text, [o["id"], *o.get("names", [])])), None)
            return _result(hero_id, "use_item", raw_text, "wits", target_item=item, target_hero=target)
    if _has(text, RESURRECT):
        others = context.get("others_in_scene", [])
        target = next((o["id"] for o in others if _mentions(text, [o["id"], *o.get("names", [])])), None)
        if target is None:
            target = next((o["id"] for o in others if o.get("dead")), None)
        return _result(hero_id, "resurrect", raw_text, "spirit", target_hero=target)
    if _has(text, HEAL):
        return _result(hero_id, "heal", raw_text, "wits", target_hero=next(
            (o["id"] for o in others if _mentions(text, [o["id"], *o.get("names", [])])), None))
    if _has(text, COMBAT):
        return _result(hero_id, "combat", raw_text, "strength", target_enemy=enemy)

    # --- цели ---
    target_hero = next((o["id"] for o in others
                        if _mentions(text, [o["id"], *o.get("names", [])]) and o["id"] != hero_id), None)
    zone = None
    for zone_id in context.get("zones", []):
        words = list(aliases.get(zone_id, [])) + ([zone_names[zone_id]] if zone_id in zone_names else [])
        if _mentions(text, words):
            zone = zone_id
            break
    task = None
    if zone:
        task = next((t for t in tasks if t.get("zone") == zone and t.get("level", 0) >= 1), None)
    if task is None and zone is None:  # если зона названа явно, задачу по словам подсказок не угадываем
        for t in tasks:
            phrase_words = " ".join(t.get("phrases", {}).values()).lower().split()
            # глаголы в неопределённой форме («проверить», «следить») не опознают задачу, только существительные
            keys = [w for w in phrase_words if len(w) > 4 and not w.endswith(("ть", "ться"))]
            if keys and _mentions(text, keys) and t.get("level", 0) >= 1:
                task = t
                zone = zone or t.get("zone")
                break

    edge: dict[str, Any] = {}
    if _has(text, CAREFUL) or ("факел" in text and any("факел" in n for n in item_names)):
        edge.update(advantage=True, edge_reason="осторожность" if _has(text, CAREFUL) else "факел")
    if _has(text, RUSHED):
        edge.update(disadvantage=True, edge_reason="спешка")

    side = None
    if target_hero and _has(text, WHISPER):
        side = {"type": "whisper", "target_hero": target_hero, "content": raw_text}
    elif target_hero and _has(text, SHOUT):
        side = {"type": "shout", "target_hero": target_hero, "content": raw_text}

    wants_move = _has(text, MOVE)
    wants_look = _has(text, INVESTIGATE)
    asks = target_hero is not None and _has(text, PROPOSE)

    # Основное действие
    explicit = wants_look or wants_move or asks
    if zone and (explicit or (task and side is None)):
        stat = "wits"
        action = "investigate" if (wants_look or task or asks) else "move"
        if _has(text, CAREFUL) and not wants_look and not task:
            action, stat = "sneak", "agility"
        if action == "move":
            stat = "agility"
        main = _result(hero_id, action, raw_text, stat, target_zone=zone,
                       target_task=task["id"] if task else None, **edge,
                       requires_move_to=zone if zone != current_zone else None, side_action=side)
        if target_hero and asks:
            main["needs_consent_from"] = [target_hero]
        return main

    if target_hero and asks and not _has(text, WHISPER):
        t = task["id"] if task else None
        return _result(hero_id, "propose", raw_text, "spirit", target_hero=target_hero, target_task=t,
                       needs_consent_from=[target_hero], side_action=side)

    if side:
        return _result(hero_id, "wait", raw_text, "spirit", side_action=side, target_hero=target_hero)

    if wants_look:
        here = next((t for t in tasks if t.get("zone") == current_zone and t.get("level", 0) >= 1), None)
        return _result(hero_id, "investigate", raw_text, "wits", target_zone=current_zone,
                       target_task=here["id"] if here else None, **edge)

    if _has(text, ITEM):
        return _result(hero_id, "use_item", raw_text, "agility")

    if _has(text, WAIT):
        return _result(hero_id, "wait", raw_text, "wits")

    if _has(text, TALK):
        return _result(hero_id, "talk", raw_text, "spirit", free_actions=[raw_text])

    vague = _has(text, ("действую", "делаю", "что-то", "что-нибудь", "поступлю"))
    if wants_move or vague or len(text.split()) < 2 or len(text) < 5:
        return clarify("Что именно делает герой? Опишите действие чуть подробнее.")
    # Принцип «Да, и…»: любая осмысленная заявка допустима, сервер назначит проверку.
    stat = ("strength" if _has(text, STRONG) else "agility" if _has(text, NIMBLE)
            else "spirit" if _has(text, SPIRITUAL) else "wits")
    return _result(hero_id, "free_improvisation", raw_text, stat, **edge,
                   high_stakes=_has(text, ("невозможн", "безумн", "одним ударом")))


LEVERAGE = ("нож у горла", "приставляю нож", "приставлю нож", "заплачу", "монет", "серебр", "золот", "твой друг",
            "твоего друга", "отпущу", "иначе убь", "пощажу", "пощад")
CAPTURE = ("плен", "оглуш", "живым", "не убива", "связ")

KIND_WORDS = {
    "stealth": ("крад", "прокрад", "скрыт", "незаметн"), "water": ("плы", "корабл", "парус", "весл", "лодк", "волн"),
    "tracking": ("след", "добыч", "выслеж", "охот"), "thievery": ("взлом", "замок", "отмыч", "карман", "украс", "стащ"),
    "lore": ("миф", "легенд", "руны", "имен", "прочитать надпис", "сага"), "traps": ("ловушк", "растяжк"),
    "pursuit": ("догнать", "погон", "убежать", "бегом"), "spirit": ("страх", "проклят", "дух"),
    "craft": ("починить", "ремонт", "кузн", "смастер"),
}


def interpret_local(raw_text: str, context: dict[str, Any]) -> dict[str, Any]:
    """Офлайн-разбор: ядро плюс способности героя (по названию) и вид проверки для даров и слабостей."""
    out = _interpret_core(raw_text, context)
    text = " ".join(raw_text.lower().split())
    ability = next((a for a in context.get("abilities", []) if "available" in a and a["name"].lower() in text), None)
    if ability:
        out.update(uses_ability=ability["key"], needs_clarification=False, clarifying_question=None, is_possible=True)
        if out["action_type"] in ("wait", "talk"):
            out["action_type"] = "use_ability"
        others = context.get("others_in_scene", [])
        target = next((o["id"] for o in others if _mentions(text, [o["id"], *o.get("names", [])])), None)
        if ability["effect"] in ("grant_advantage_allies", "heal") and target:
            out["target_hero"] = target
    if out["action_type"] == "interrogate" and _has(text, LEVERAGE):
        out["leverage"] = True
        out["leverage_reason"] = next(w for w in LEVERAGE if w in text)
    if out["action_type"] == "combat" and _has(text, CAPTURE):
        out["capture"] = True
    if not out.get("check_kind"):
        out["check_kind"] = next((k for k, words in KIND_WORDS.items() if _has(text, words)), None)
    return out
