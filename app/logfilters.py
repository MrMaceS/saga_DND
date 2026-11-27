"""Фильтры журнала. На Windows (Proactor) закрытие сокета клиентом при стриминге видео (206 Partial Content)
пишет в консоль ошибку `ConnectionResetError: [WinError 10054]` из `_call_connection_lost`. Это штатный разрыв:
телефон или Стол перемотали видео или закрыли вкладку. Прячем только его, остальные ошибки asyncio остаются.
"""
import logging
import sys

_BENIGN = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)


class BenignDisconnectFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        if isinstance(exc, _BENIGN):
            return False
        text = record.getMessage()
        return not ("_call_connection_lost" in text and ("10054" in text or "10053" in text))


def install(force: bool = False) -> None:
    """Включает фильтр на Windows (или принудительно, для тестов)."""
    if force or sys.platform == "win32":
        logging.getLogger("asyncio").addFilter(BenignDisconnectFilter())
