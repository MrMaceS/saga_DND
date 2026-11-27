"""Контекст героя для разбора заявок и проверка ответа ИИ по этому контексту (сам запрос ИИ №1 в app/ai/turn.py)."""
from typing import Any


def build_interpreter_context(hero_id: str, known_zones: list[str], zone_aliases: dict[str, list[str]],
                              known_tasks: list[dict[str, Any]], visible_enemies: list[dict[str, Any]],
                              visible_terrain: list[dict[str, Any]], items: list[str], abilities: list[str],
                              hero_positions: dict[str, str], **extra: Any) -> dict[str, Any]:
    """Контекст ТОЛЬКО из того, что знает герой (скрытые зоны и факты сюда не попадают)."""
    context = {
        "hero_id": hero_id, "zones": known_zones, "zone_aliases": zone_aliases, "tasks": known_tasks,
        "enemies": visible_enemies, "terrain": visible_terrain, "items": items, "abilities": abilities,
        "others_in_scene": [{"id": hid, "zone": zone} for hid, zone in hero_positions.items() if hid != hero_id],
    }
    context.update(extra)
    return context


def validate_against_context(result: dict[str, Any], context: dict[str, Any]) -> list[str]:
    """Проверка id по контексту героя. Пустой список = всё в порядке."""
    errors: list[str] = []
    zones = set(context.get("zones", []))
    task_ids = {t["id"] for t in context.get("tasks", []) if "id" in t}
    hero_ids = {o["id"] for o in context.get("others_in_scene", [])}
    for field in ("target_zone", "requires_move_to"):
        if result.get(field) and zones and result[field] not in zones:
            errors.append(f"{field}={result[field]!r} нет в списке известных зон")
    if result.get("target_task") and context.get("tasks") is not None and result["target_task"] not in task_ids:
        # неразведанная задача не существует для героя
        if task_ids or context.get("tasks") == []:
            errors.append(f"target_task={result['target_task']!r} героем не обнаружена")
    for hero in [result.get("target_hero"), *(result.get("needs_consent_from") or [])]:
        if hero and hero_ids and hero not in hero_ids:
            errors.append(f"герой {hero!r} не найден")
    enemy_ids = {e["id"] for e in [*context.get("enemies", []), *context.get("captives", [])] if "id" in e}
    if result.get("target_enemy") and enemy_ids and result["target_enemy"] not in enemy_ids:
        errors.append(f"цель {result['target_enemy']!r} здесь не найдена")
    side = result.get("side_action")
    if side and hero_ids and side.get("target_hero") not in hero_ids:
        errors.append(f"side_action.target_hero={side.get('target_hero')!r} не найден")
    return errors
