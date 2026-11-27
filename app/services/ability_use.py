"""Способности героев в партии (раздел 7а): сервер проверяет доступность, цену и «раз за сцену»,
хп и состояние меняет сам. Повествовательные эффекты описывает ИИ в рамках написанного текста."""
import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.engine import abilities, content
from app.services import world
from engine import rules


async def save_state(db: AsyncSession, sid: str, hero_id: str, state: dict[str, Any]) -> None:
    await db.execute(text("UPDATE hero_state SET abilities_json = :a WHERE session_id = :s AND hero_id = :h"),
                     {"a": json.dumps(state, ensure_ascii=False), "s": sid, "h": hero_id})


async def change_hp(db: AsyncSession, sid: str, hero_id: str, delta: int, *, floor: int = 1) -> int:
    """Меняет хп героя: цена способности не убивает (пол floor), лечение не выше 100. Возвращает новое значение."""
    row = await world.row(db, "SELECT hp FROM hero_state WHERE session_id = :s AND hero_id = :h", s=sid, h=hero_id)
    new = max(floor, min(rules.HERO_HP, row["hp"] + delta)) if delta < 0 else min(rules.HERO_HP, row["hp"] + delta)
    await db.execute(text("UPDATE hero_state SET hp = :hp WHERE session_id = :s AND hero_id = :h"),
                     {"hp": new, "s": sid, "h": hero_id})
    return new


def check_ability(hero: dict[str, Any], hs: dict[str, Any], parsed: dict[str, Any], *, has_fire: bool,
                  allies_in_zone: list[str]) -> tuple[str | None, str | None]:
    """(ключ способности, причина отказа). Ключа нет, если заявка не про способность."""
    key = abilities.resolve_key(hero, parsed.get("uses_ability"))
    if key is None:
        return None, None
    err = abilities.activation_error(hero, hs["abilities"], key, hs["hp"], has_fire=has_fire)
    if err is None and abilities.needs_target(hero[key]) and parsed.get("target_hero") not in allies_in_zone:
        err = f"«{hero[key]['name']}»: назови союзника в зоне."
    if err is None and hero[key]["effect"] == "heal":
        target = parsed.get("target_hero") or hs["hero_id"]
        if target != hs["hero_id"] and target not in allies_in_zone:
            err = "Лечить некого: союзника нет в зоне."
    return key, err


async def activate(db: AsyncSession, session: dict[str, Any], hero_id: str, key: str, parsed: dict[str, Any]) -> str:
    """Применяет способность: цена в хп, пометка «раз за сцену», заряды и выдачи союзникам. Возвращает текст для ленты."""
    sid = session["id"]
    heroes = content.heroes_catalog()
    hero = heroes[hero_id]
    rows = await world.all_hero_rows(db, sid)
    me = next(r for r in rows if r["hero_id"] == hero_id)
    zone_mates = [r["hero_id"] for r in rows if r["zone_id"] == me["zone_id"]]
    states = {r["hero_id"]: abilities.normalized(r["abilities"]) for r in rows}
    out = abilities.activate(hero, hero_id, key, states, zone_mates, parsed.get("target_hero"))
    for hid, st in states.items():
        await save_state(db, sid, hid, st)
    if out["hp_cost"]:
        await change_hp(db, sid, hero_id, -out["hp_cost"])
    if out["heal"]:
        target, amount = out["heal"]
        await change_hp(db, sid, target, amount)
    first = hero["name"].split()[0]
    cost = f" Цена: −{out['hp_cost']} хп." if out["hp_cost"] else ""
    return f"{first}: «{out['name']}». {out['text']}{cost}"


async def take_reroll(db: AsyncSession, sid: str) -> str | None:
    """Первый провал хода можно перебросить, если кто-то из живых героев применил «Руну судьбы». Возвращает
    название способности и гасит заряд, либо None."""
    for h in await world.all_hero_rows(db, sid):
        st = abilities.normalized(h["abilities"])
        if st["self"].get("reroll") and not rules.is_dead(h["hp"]):
            st["self"].pop("reroll")
            await save_state(db, sid, h["hero_id"], st)
            return st["self"].get("source") or "Руна судьбы"
    return None


async def end_of_turn(db: AsyncSession, sid: str) -> None:
    for h in await world.all_hero_rows(db, sid):
        await save_state(db, sid, h["hero_id"], abilities.end_of_turn(h["abilities"]))


async def finish_check(db: AsyncSession, session: dict[str, Any], hero_id: str, outcome: rules.Outcome) -> None:
    """После проверки гаснут заряды героя; если выданное преимущество не помогло, платит тот, кто его выдал."""
    sid = session["id"]
    row = await world.hero_row(db, sid, hero_id)
    state, spent = abilities.consume_after_check(row["abilities"], hero_id)
    await save_state(db, sid, hero_id, state)
    if outcome in rules.FAILURES:
        for g in spent:
            if g.get("on_fail_cost_hp"):
                await change_hp(db, sid, g["source"], -g["on_fail_cost_hp"])
