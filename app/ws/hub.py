"""Менеджер WebSocket-подключений: Стол (по сессии) и Руки (по токену устройства)."""
import asyncio
import logging
from dataclasses import dataclass

from fastapi import WebSocket

logger = logging.getLogger(__name__)


@dataclass
class HandConn:
    ws: WebSocket
    session_id: str
    hero_id: str | None


class Hub:
    def __init__(self) -> None:
        self.tables: dict[str, list[WebSocket]] = {}
        self.hands: dict[str, HandConn] = {}  # device_token -> соединение
        self.busy = 0  # сколько обработчиков отключения ещё работает (нужно для аккуратной остановки)
        self.handlers: set[asyncio.Task] = set()   # задачи WebSocket-обработчиков: их отменяет остановка приложения
        self.closing = False

    def reset(self) -> None:
        self.tables.clear()
        self.hands.clear()
        self.handlers.clear()
        self.busy = 0
        self.closing = False

    def track(self) -> None:
        """Обработчик сокета регистрирует свою задачу, чтобы остановка могла её отменить, даже если клиент молчит."""
        task = asyncio.current_task()
        if task is not None:
            self.handlers.add(task)

    def untrack(self) -> None:
        task = asyncio.current_task()
        if task is not None:
            self.handlers.discard(task)

    def spawn(self, coro) -> None:
        """Фоновая работа (рассказ диктора после хода): живёт отдельной задачей, `close_all` дожидается её."""
        task = asyncio.ensure_future(coro)
        self.handlers.add(task)
        task.add_done_callback(self.handlers.discard)

    async def detached(self, coro):
        """Выполняет работу с БД отдельной задачей, которую отмена обработчика не рвёт посередине.

        Отмена (выход тестового клиента, остановка приложения) приходит из cancel scope anyio и повторяется на каждом
        `await` обработчика. Запрос к БД, оборванный так, оставлял «убитое» соединение, и остановка цикла событий
        вечно ждала его закрытия (`aiosqlite._terminate_graceful_close`). Отдельная задача доживает до конца, а
        `close_all` дожидается её до закрытия БД.
        """
        task = asyncio.ensure_future(coro)
        self.handlers.add(task)
        task.add_done_callback(self.handlers.discard)
        return await asyncio.shield(task)

    async def close_all(self, code: int = 1001, timeout: float = 3.0, grace: float = 5.0) -> None:
        """Остановка приложения: закрыть все сокеты, отменить обработчики и дождаться их выхода (до закрытия БД).

        Иначе клиент, не закрывший сокет (упавший тест, пропавший телефон), оставляет задачу висеть, и
        остановка цикла событий ждёт её вечно (на Windows это зависание в `_cancel_all_tasks`).
        """
        self.closing = True
        for token in list(self.hands):
            await self.kick(token, code)
        for sid in list(self.tables):
            for ws in list(self.tables.pop(sid, [])):
                try:
                    await ws.close(code=code)
                except Exception:
                    pass
        # Сначала даём обработчикам закончиться самим: у отключившегося клиента они дописывают статус в БД, и отмена
        # посреди запроса оставляла «убитое» соединение пула (на Windows и в полном прогоне pytest это вешало остановку).
        pending = [t for t in self.handlers if t is not asyncio.current_task() and not t.done()]
        if pending:
            _, pending_set = await asyncio.wait(pending, timeout=grace)
            for task in pending_set:             # молчащий клиент (сокет забыт): отменяем только его обработчик
                task.cancel()
            if pending_set:
                await asyncio.wait(pending_set, timeout=timeout)
        for _ in range(int(timeout / 0.05)):     # обработчики в `finally` ещё пишут в БД: ждём, пока они закончат
            if self.busy <= 0:
                break
            await asyncio.sleep(0.05)
        self.handlers.clear()

    # --- регистрация ---
    def add_table(self, session_id: str, ws: WebSocket) -> None:
        self.tables.setdefault(session_id, []).append(ws)

    def add_hand(self, token: str, session_id: str, hero_id: str | None, ws: WebSocket) -> None:
        self.hands[token] = HandConn(ws, session_id, hero_id)

    def remove_table(self, session_id: str, ws: WebSocket) -> None:
        if ws in self.tables.get(session_id, []):
            self.tables[session_id].remove(ws)

    def remove_hand(self, token: str, ws: WebSocket) -> None:
        conn = self.hands.get(token)
        if conn and conn.ws is ws:
            del self.hands[token]

    async def kick(self, token: str, code: int = 4000) -> None:
        """Закрывает соединение устройства (вышел из саги). Код 4000 клиент трактует как «не переподключаться»."""
        conn = self.hands.pop(token, None)
        if conn:
            try:
                await conn.ws.close(code=code)
            except Exception:
                pass

    async def drop_session(self, session_id: str, code: int = 4000) -> None:
        for token in self.hand_tokens(session_id):
            await self.kick(token, code)
        for ws in list(self.tables.pop(session_id, [])):
            try:
                await ws.close(code=code)
            except Exception:
                pass

    def set_hero(self, token: str, hero_id: str | None) -> None:
        if token in self.hands:
            self.hands[token].hero_id = hero_id

    def hand_tokens(self, session_id: str) -> list[str]:
        return [t for t, c in self.hands.items() if c.session_id == session_id]

    def is_connected(self, session_id: str, hero_id: str) -> bool:
        return any(c.session_id == session_id and c.hero_id == hero_id for c in self.hands.values())

    # --- отправка ---
    async def _send(self, ws: WebSocket, message: dict) -> bool:
        try:
            await ws.send_json(message)
            return True
        except Exception as e:  # соединение разорвано
            logger.info("ws send failed: %s", e)
            return False

    async def send_table(self, session_id: str, message: dict) -> None:
        for ws in list(self.tables.get(session_id, [])):
            if not await self._send(ws, message):
                self.remove_table(session_id, ws)

    async def send_token(self, token: str, message: dict) -> None:
        conn = self.hands.get(token)
        if conn and not await self._send(conn.ws, message):
            self.remove_hand(token, conn.ws)

    async def send_hero(self, session_id: str, hero_id: str, message: dict) -> None:
        for token, conn in list(self.hands.items()):
            if conn.session_id == session_id and conn.hero_id == hero_id:
                await self.send_token(token, message)

    async def send_all(self, session_id: str, message: dict) -> None:
        await self.send_table(session_id, message)
        for token in self.hand_tokens(session_id):
            await self.send_token(token, message)


hub = Hub()
manager = hub  # обратная совместимость имени
