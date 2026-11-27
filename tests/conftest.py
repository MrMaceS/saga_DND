import os
import sys
import tempfile
from pathlib import Path

# Окружение должно быть настроено ДО импорта приложения (движок БД создаётся при импорте).
_TMP = tempfile.mkdtemp(prefix="saga_tests_")
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP}/test.db"
os.environ["GEMINI_API_KEY"] = ""
os.environ["DEV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_globals():
    from app.ai import queue as ai_queue
    from app.ai import service
    from app.engine import dice_provider
    from app.services import turn_ai, votes
    from app.ws.hub import hub
    hub.reset()
    ai_queue.reset_for_tests()
    turn_ai.PARSING.clear()
    votes._memory.clear()
    dice_provider.set_roller(None)
    service.set_ai_client_for_tests(None)
    yield
    hub.reset()


class _TrackedWebSocket:
    """Обёртка над сессией websocket_connect: помнит, открыта ли она, чтобы фикстура закрыла забытые."""

    def __init__(self, session, bag: list):
        self._session, self._open = session, False
        bag.append(self)

    def __enter__(self):
        ws = self._session.__enter__()
        self._open = True
        return ws

    def __exit__(self, *exc):
        self._open = False
        return self._session.__exit__(*exc)

    def force_close(self) -> None:
        if self._open:
            self._open = False
            try:
                self._session.__exit__(None, None, None)
            except Exception:       # сервер мог закрыть сокет сам
                pass


@pytest.fixture()
def client():
    """TestClient, который гарантированно закрывает все сокеты до выхода из lifespan.

    Тест, упавший посреди партии (или забывший g.close()), оставлял открытый WebSocket: portal anyio ждал его
    задачу в `thread.join()` и на Windows (Proactor, GetQueuedCompletionStatus) teardown висел до timeout.
    """
    from app.main import app
    opened: list[_TrackedWebSocket] = []
    with TestClient(app) as c:
        original = c.websocket_connect
        c.websocket_connect = lambda *a, **kw: _TrackedWebSocket(original(*a, **kw), opened)
        try:
            yield c
        finally:
            for ws in reversed(opened):
                ws.force_close()
