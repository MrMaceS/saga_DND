import json
import logging
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings

logger = logging.getLogger(__name__)
ROOT_DIR = Path(__file__).resolve().parent.parent.parent

Path(ROOT_DIR / "data").mkdir(exist_ok=True)
if settings.database_url.startswith("sqlite") and ":///" in settings.database_url:
    Path(settings.database_url.split(":///", 1)[1]).parent.mkdir(parents=True, exist_ok=True)
engine = create_async_engine(settings.database_url, echo=False, connect_args={"timeout": 30})


@event.listens_for(engine.sync_engine, "connect")
def _sqlite_pragmas(dbapi_connection, _record):
    """WAL и ожидание блокировки: параллельные чтения и записи не должны падать с «database is locked»."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

# Столбцы, добавленные после первой версии схемы (для баз, созданных раньше).
ADDED_COLUMNS = {
    "game_session": [("table_token", "TEXT"), ("player_count", "INTEGER NOT NULL DEFAULT 2"),
                     ("round_phase", "TEXT NOT NULL DEFAULT 'declaring'")],
    "player_binding": [("ready", "INTEGER NOT NULL DEFAULT 0")],
    "hero_state": [("pending_zone", "TEXT"), ("hp", "INTEGER NOT NULL DEFAULT 100")],
    "injury": [("bleeding", "INTEGER NOT NULL DEFAULT 0")],
    "task": [("public_level", "INTEGER NOT NULL DEFAULT 0")],
    "clock": [("resolved", "INTEGER NOT NULL DEFAULT 0")],
    "dice_roll": [("natural2", "INTEGER"), ("mode", "TEXT")],
}


def _split_sql(schema_sql: str) -> list[str]:
    lines = []
    for line in schema_sql.split("\n"):
        if line.strip().startswith("--"):
            continue
        lines.append(line.split("--")[0])
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


async def init_db() -> None:
    """Создаёт таблицы, донастраивает старые базы и заполняет каталог героев."""
    schema_path = ROOT_DIR / "data" / "schema.sql"
    if not schema_path.exists():
        raise RuntimeError(f"Не найдена схема БД: {schema_path}")

    async with engine.begin() as conn:
        for statement in _split_sql(schema_path.read_text(encoding="utf-8")):
            await conn.exec_driver_sql(statement)
        for table, columns in ADDED_COLUMNS.items():
            existing = {r[1] for r in (await conn.exec_driver_sql(f"PRAGMA table_info({table})")).fetchall()}
            for name, ddl in columns:
                if name not in existing:
                    logger.warning("Миграция: %s.%s", table, name)
                    await conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

        heroes = json.loads((ROOT_DIR / "data" / "heroes.json").read_text(encoding="utf-8"))["heroes"]
        for hero in heroes:
            await conn.execute(
                text("INSERT INTO hero_template (id, data_json) VALUES (:id, :data) "
                     "ON CONFLICT(id) DO UPDATE SET data_json = excluded.data_json"),
                {"id": hero["id"], "data": json.dumps(hero, ensure_ascii=False)},
            )


async def get_session() -> AsyncSession:
    """Dependency для FastAPI."""
    async with async_session() as session:
        yield session
