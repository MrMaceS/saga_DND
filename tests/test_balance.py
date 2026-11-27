"""Баланс Free-Flow: лимит контратак, «при смерти» не добивают, провал не закрывает часы, тик по числу героев, пути Windows."""
import asyncio
import json
from pathlib import Path

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

from app.db.engine import _split_sql
from app.engine import content, dice_provider
from app.engine.dice import DiceRoller
from app.services import resolve
from engine import rules
from helpers import Game, roll_it, until_state, enemy_numbers

SCHEMA = (Path(__file__).resolve().parent.parent / "data" / "schema.sql").read_text(encoding="utf-8")


@pytest.fixture()
def game(client):
    g = Game(client)
    g.start()
    yield g
    g.close()


def go(game, hero, ws, zone):
    game.send(hero, "move.step", target_zone=zone)
    until_state(ws, lambda s: s["view"]["zone_id"] == zone)


# ------------------------------------------------------- ответный удар врага (интеграция на сервере)
def test_every_combat_action_provokes_one_retaliation_with_a_defense_roll(game):
    a = game.connect("astrid")
    go(game, "astrid", a, "rocks")
    game.dice(1, 1, 5)                                        # удар: нат.1; защита: нат.1 (полный урон 18); d6 = 5
    roll_it(game, "astrid", game.say("astrid", "Бью стража"))
    st = game.hand_state("astrid")["hero"]
    hit = enemy_numbers("fog_guard")["attack"]
    assert st["hp"] == 100 - hit and len(st["wounds"]) == 1
    game.dice(1, 1, 20)                                       # рана руки: удар с помехой (два кубика); защита полная
    roll_it(game, "astrid", game.say("astrid", "Бью стража ещё"))
    st = game.hand_state("astrid")["hero"]
    assert st["hp"] == 100 - hit - rules.BLEED_PER_ACTION and len(st["wounds"]) == 1      # тяжёлая рана кровоточит


# ---------------------------------------------- БД в памяти для проверок движка
def run_db(coro_fn):
    async def main():
        engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

        @event.listens_for(engine.sync_engine, "connect")
        def _no_fk(dbapi_conn, _record):          # каталог героев в этой мини-БД не нужен
            dbapi_conn.execute("PRAGMA foreign_keys = OFF")
        async with engine.begin() as conn:
            for statement in _split_sql(SCHEMA):
                await conn.exec_driver_sql(statement)
        try:
            async with AsyncSession(engine, expire_on_commit=False) as db:
                return await coro_fn(db)
        finally:
            await engine.dispose()
    return asyncio.run(main())


async def seed(db, turn_status="idle", clock=(1, 3)):
    await db.execute(text("INSERT INTO hero_template (id, data_json) VALUES ('astrid', '{}')"))
    await db.execute(text("INSERT INTO game_session (id, name, story_id, join_code, status, settings_json, round_no, "
                          "round_phase, player_count) VALUES ('s1','Тест','ship_without_crew','ABC','playing','{}',5,'declaring',2)"))
    await db.execute(text("INSERT INTO player_binding (session_id, player_name, device_token, status, hero_id, turn_status) "
                          "VALUES ('s1','Б','tok','active','astrid',:t)"), {"t": turn_status})
    await db.execute(text("INSERT INTO hero_state (session_id, hero_id, stats_json, endurance, abilities_json, inventory_json, "
                          "secrets_json, zone_id) VALUES ('s1','astrid','{}',3,'{}','[]','{}','rocks')"))
    await db.execute(text("INSERT INTO clock (session_id, id, location_id, segments, filled, resolved) "
                          "VALUES ('s1','third_strike','ship',:n,:f,0)"), {"n": clock[1], "f": clock[0]})
    await db.commit()


def test_hit_takes_hp_and_a_strong_hit_leaves_a_wound_by_d6_body_part():
    async def scenario(db):
        await seed(db)
        session = {"id": "s1", "round_no": 5}
        light = await resolve.hurt_hero(db, session, "astrid", 10)         # слабее порога: только хп
        heavy = await resolve.hurt_hero(db, session, "astrid", 45)         # тяжёлая рана
        rows = (await db.execute(text("SELECT body_part, severity, bleeding FROM injury"))).fetchall()
        hp = (await db.execute(text("SELECT hp FROM hero_state"))).scalar()
        return light, heavy, [tuple(r) for r in rows], hp
    dice_provider.set_roller(DiceRoller(preset=[5]))                       # d6 = 5: рука
    light, heavy, rows, hp = run_db(scenario)
    assert light == ["hero hit: -10"] and heavy[:2] == ["hero hit: -45", "injury: arm, heavy"]
    assert rows == [("arm", "heavy", 1)] and hp == 45


def test_zero_hp_downs_the_hero_and_hp_never_goes_below_zero():
    async def scenario(db):
        await seed(db)
        session = {"id": "s1", "round_no": 5}
        effects = await resolve.hurt_hero(db, session, "astrid", 500)
        hp = (await db.execute(text("SELECT hp FROM hero_state"))).scalar()
        status = (await db.execute(text("SELECT turn_status FROM player_binding"))).scalar()
        return effects, hp, status
    dice_provider.set_roller(DiceRoller(preset=[2]))
    effects, hp, status = run_db(scenario)
    assert "hero dead" in effects and hp == 0 and status == "downed"


def test_bleeding_takes_five_hp_per_action_until_bandaged():
    async def scenario(db):
        await seed(db)
        await resolve.apply_wound(db, {"id": "s1", "round_no": 5}, "astrid", rules.Severity.HEAVY, rules.BodyPart.TORSO)
        loss = await resolve.bleeding_before_action(db, "s1", "astrid")
        await resolve.bleed(db, "s1", "astrid", loss)
        await resolve.bleed(db, "s1", "astrid", loss)
        hp = (await db.execute(text("SELECT hp FROM hero_state"))).scalar()
        await db.execute(text("UPDATE injury SET bleeding = 0"))
        return loss, hp, await resolve.bleeding_before_action(db, "s1", "astrid")
    assert run_db(scenario) == (5, 90, 0)


# ---------------------------------------------------------------------- часы
def test_failure_pressure_never_fills_the_last_segment():
    async def scenario(db):
        await seed(db, clock=(1, 3))
        a = await resolve._bump_clock(db, "s1", "third_strike", 2, spare_last=True)    # 1 -> 2, а не 3
        b = await resolve._bump_clock(db, "s1", "third_strike", 2, spare_last=True)    # уже segments-1: стоит
        filled = (await db.execute(text("SELECT filled FROM clock"))).scalar()
        c = await resolve._bump_clock(db, "s1", "third_strike", 1)                     # регулярный тик закрывает
        return a, b, filled, c, (await db.execute(text("SELECT filled FROM clock"))).scalar()
    assert run_db(scenario) == (1, 0, 2, 1, 3)



# ------------------------------------------------------------- Windows / POSIX
@pytest.mark.parametrize("raw", ["audio/cutscenes/cs_prologue.mp3", "audio\\cutscenes\\cs_prologue.mp3"])
def test_cutscene_audio_url_has_forward_slashes_for_posix_and_windows_paths(raw, monkeypatch):
    catalog = {"cs_win": {"id": "cs_win", "audio": raw}}
    monkeypatch.setattr(content, "cutscenes_catalog", lambda: catalog)
    url = content.cutscene_payload("cs_win")["audio_url"]
    assert "\\" not in (url or "")
    assert url is None or url.startswith("/assets/audio/cutscenes/cs_prologue.")


def test_to_posix_normalises_both_styles():
    assert content.to_posix("a\\b\\c.mp3").as_posix() == "a/b/c.mp3" == content.to_posix("a/b/c.mp3").as_posix()


def test_assets_manifest_uses_forward_slashes(client):
    files = client.get("/api/assets/manifest").json()["files"]
    assert files and all("\\" not in f for f in files)
