"""Windows: шум WinError 10054 скрыт, но настоящие ошибки видны; журнал ошибок телефонов."""
import logging

from app.api import clientlog
from app.logfilters import BenignDisconnectFilter


def record(msg="", exc=None, name="asyncio"):
    return logging.LogRecord(name, logging.ERROR, __file__, 1, msg, None, (type(exc), exc, None) if exc else None)


def test_connection_reset_is_hidden_but_real_errors_are_not():
    f = BenignDisconnectFilter()
    assert f.filter(record("Exception in callback _ProactorBasePipeTransport._call_connection_lost()", ConnectionResetError(10054, "WinError 10054"))) is False
    assert f.filter(record("x", ConnectionAbortedError())) is False
    assert f.filter(record("Exception in callback _call_connection_lost() [WinError 10054]")) is False
    assert f.filter(record("Task exception was never retrieved", ValueError("настоящая ошибка"))) is True
    assert f.filter(record("обычное сообщение")) is True


def test_filter_is_attached_to_the_asyncio_logger_when_forced():
    from app import logfilters
    lg = logging.getLogger("asyncio")
    before = len(lg.filters)
    logfilters.install(force=True)
    assert len(lg.filters) == before + 1 and isinstance(lg.filters[-1], BenignDisconnectFilter)
    lg.removeFilter(lg.filters[-1])


def test_client_log_accepts_reports_and_rate_limits(client, caplog):
    caplog.set_level(logging.INFO, logger="saga.client")
    r = client.post("/api/client-log", json={"tag": "hand", "kind": "prev-crash", "message": "оборвалась", "nav": "reload", "mem": 2})
    assert r.status_code == 204
    assert any("prev-crash" in rec.getMessage() and "reload" in rec.getMessage() for rec in caplog.records)
    assert client.post("/api/client-log", json={"tag": "t", "kind": "boot", "x": "y" * 5000}).status_code == 204
    assert clientlog.allowed("9.9.9.9", now=0) and not all(clientlog.allowed("8.8.8.8", now=1) for _ in range(clientlog.LIMIT_PER_MINUTE + 1))
