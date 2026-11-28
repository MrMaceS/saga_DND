import json
import random
import string
import uuid

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.errors import SagaError
from app.engine import content

DEFAULT_SETTINGS = {"reader_mode": "off", "cruelty": "restrained", "ambience": "on"}
ALPHABET = string.ascii_uppercase.replace("O", "").replace("I", "") + "23456789"


def generate_join_code() -> str:
    """8-символьный код без похожих символов (нет O, I, 0, 1)."""
    return "".join(random.SystemRandom().choices(ALPHABET, k=8))


def _row_dict(row) -> dict:
    return dict(row._mapping)


class SessionRepository:
    def __init__(self, db_session: AsyncSession):
        self.db = db_session

    async def health_check(self) -> bool:
        try:
            await self.db.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    async def create_session(self, name: str, story_id: str, player_count: int) -> dict:
        story = content.story_by_id(story_id)
        if story is None or not story["playable"]:
            raise SagaError("story_unavailable")
        session_id, table_token = str(uuid.uuid4()), uuid.uuid4().hex
        for _ in range(10):
            join_code = generate_join_code()
            try:
                await self.db.execute(
                    text("INSERT INTO game_session (id, name, story_id, join_code, table_token, player_count, "
                         "status, settings_json) VALUES (:id, :name, :story, :code, :tt, :pc, 'lobby', :set)"),
                    {"id": session_id, "name": name.strip(), "story": story_id, "code": join_code,
                     "tt": table_token, "pc": player_count, "set": json.dumps(DEFAULT_SETTINGS)})
                await self.db.commit()
                return {"session_id": session_id, "join_code": join_code, "table_token": table_token}
            except IntegrityError:
                await self.db.rollback()
        raise SagaError("invalid_state", "Не удалось создать уникальный код")

    async def get_session_by_code(self, join_code: str) -> dict | None:
        res = await self.db.execute(text("SELECT * FROM game_session WHERE join_code = :c"),
                                    {"c": join_code.strip().upper()})
        row = res.fetchone()
        return _row_dict(row) if row else None

    async def require_session(self, join_code: str) -> dict:
        session = await self.get_session_by_code(join_code)
        if not session:
            raise SagaError("session_not_found")
        return session

    async def require_table(self, join_code: str, table_token: str | None) -> dict:
        session = await self.require_session(join_code)
        if not table_token or table_token != session["table_token"]:
            raise SagaError("unauthorized", "Неверный токен Стола")
        return session

    async def players(self, session_id: str) -> list[dict]:
        res = await self.db.execute(
            text("SELECT * FROM player_binding WHERE session_id = :s ORDER BY rowid"), {"s": session_id})
        return [_row_dict(r) for r in res.fetchall()]

    async def player_by_token(self, session_id: str, token: str) -> dict | None:
        res = await self.db.execute(
            text("SELECT * FROM player_binding WHERE session_id = :s AND device_token = :t"),
            {"s": session_id, "t": token})
        row = res.fetchone()
        return _row_dict(row) if row else None

    async def require_player(self, session_id: str, token: str | None) -> dict:
        player = await self.player_by_token(session_id, token or "")
        if not player:
            raise SagaError("unauthorized", "Неверный токен устройства")
        return player

    async def join_session(self, session: dict, player_name: str) -> str:
        name = " ".join(player_name.split())
        if not 1 <= len(name) <= 30:
            raise SagaError("invalid_name", "Имя должно быть от 1 до 30 символов")
        if session["status"] != "lobby":
            raise SagaError("lobby_closed")
        if len(await self.players(session["id"])) >= session["player_count"]:
            raise SagaError("session_full")
        token = str(uuid.uuid4())
        await self.db.execute(
            text("INSERT INTO player_binding (session_id, hero_id, player_name, device_token, status) "
                 "VALUES (:s, NULL, :n, :t, 'active')"), {"s": session["id"], "n": name, "t": token})
        await self.db.commit()
        return token

    async def claim_hero(self, session: dict, hero_id: str, device_token: str) -> None:
        if session["status"] not in ("lobby", "hero_select"):
            raise SagaError("invalid_state")
        if hero_id not in content.heroes_catalog():
            raise SagaError("unknown_hero")
        try:
            res = await self.db.execute(
                text("UPDATE player_binding SET hero_id = :h, ready = 0, sworn_oath = 0 "
                     "WHERE session_id = :s AND device_token = :t"),
                {"s": session["id"], "h": hero_id, "t": device_token})
            matched = res.rowcount
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            raise SagaError("hero_taken")
        if matched == 0:
            raise SagaError("unauthorized", "Неверный токен устройства")

    async def set_ready(self, session: dict, device_token: str, is_ready: bool) -> None:
        player = await self.require_player(session["id"], device_token)
        if is_ready and not player["hero_id"]:
            raise SagaError("not_ready", "Сначала выберите героя")
        await self.db.execute(
            text("UPDATE player_binding SET ready = :r WHERE session_id = :s AND device_token = :t"),
            {"r": int(is_ready), "s": session["id"], "t": device_token})
        await self.db.commit()

    async def set_oath(self, session: dict, device_token: str) -> None:
        player = await self.require_player(session["id"], device_token)
        if not player["hero_id"]:
            raise SagaError("not_ready", "Сначала выберите героя")
        await self.db.execute(
            text("UPDATE player_binding SET sworn_oath = 1 WHERE session_id = :s AND device_token = :t"),
            {"s": session["id"], "t": device_token})
        await self.db.commit()

    async def leave(self, session: dict, device_token: str) -> dict:
        """Игрок выходит из саги. В лобби его место освобождается. В игре герой остаётся под управлением диктора,
        а токен устройства меняется, чтобы старый телефон не мог вернуться в чужую партию."""
        player = await self.require_player(session["id"], device_token)
        sid, hero = session["id"], player["hero_id"]
        if session["status"] in ("lobby", "hero_select"):
            await self.db.execute(text("DELETE FROM player_binding WHERE session_id = :s AND device_token = :t"),
                                  {"s": sid, "t": device_token})
            outcome = "removed"
        else:
            await self.db.execute(
                text("UPDATE player_binding SET status = 'ai', turn_status = 'idle', device_token = :new, ready = 1 "
                     "WHERE session_id = :s AND device_token = :t"),
                {"s": sid, "t": device_token, "new": f"left-{uuid.uuid4()}"})
            if hero:
                await self.db.execute(text("UPDATE action SET status = 'rejected' WHERE session_id = :s AND hero_id = :h "
                                           "AND status IN ('draft','confirmed')"), {"s": sid, "h": hero})
            outcome = "ai"
        await self.db.commit()
        return {"outcome": outcome, "hero_id": hero, "player_name": player["player_name"]}

    async def delete_session(self, session_id: str) -> None:
        """Полное удаление саги и всех её данных (для «Отменить сагу» и очистки базы без ручной возни)."""
        from app.engine.saves import SESSION_TABLES
        for table in [*SESSION_TABLES, "save_slot"]:
            await self.db.execute(text(f"DELETE FROM {table} WHERE session_id = :s"), {"s": session_id})
        await self.db.execute(text("DELETE FROM game_session WHERE id = :s"), {"s": session_id})
        await self.db.commit()
