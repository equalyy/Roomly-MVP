# Работа с SQLite: подключение на время запроса, транзакции и создание схемы.
# Путь к пользовательской базе берётся из настройки DATABASE. Структура таблиц описана в schema.sql.

from pathlib import Path
from contextlib import contextmanager
import sqlite3

from flask import current_app, g


# Открывает SQLite с именованными столбцами в результатах и проверкой внешних ключей.
# Ожидание блокировки до 15 секунд помогает обработать одновременные запросы.
def connect(path):
    connection = sqlite3.connect(path, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 15000")
    return connection


# Лениво создаёт одно соединение на текущий контекст Flask и сохраняет его в g.
def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


# Освобождает соединение при завершении контекста приложения, даже после ошибки.
def close_db(exception=None):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


# Оборачивает изменения в BEGIN IMMEDIATE, затем делает commit либо rollback.
# Вложенный вызов использует внешнюю транзакцию, поэтому импорт нескольких записей остаётся целостным.
@contextmanager
def write_transaction():
    connection = get_db()
    if connection.in_transaction:
        yield connection
        return
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise


# Создаёт схему, включает WAL и добавляет недостающие столбцы старым базам.
# Миграции оформления и ключей импорта выполняются с сохранением существующих записей.
def init_db():
    database = Path(current_app.config["DATABASE"])
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = get_db()
    connection.execute("PRAGMA journal_mode = WAL")
    connection.executescript(Path(__file__).with_name("schema.sql").read_text())
    visual_columns = {
        "visual_mode": "TEXT NOT NULL DEFAULT 'interior'",
        "interior_theme": "TEXT NOT NULL DEFAULT 'auto'",
        "table_size": "TEXT NOT NULL DEFAULT 'large'",
        "table_shape": "TEXT NOT NULL DEFAULT 'rounded'",
        "board_kind": "TEXT NOT NULL DEFAULT 'whiteboard'",
        "has_plants": "INTEGER NOT NULL DEFAULT 1",
    }
    existing_columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(resources)")
    }
    for name, definition in visual_columns.items():
        if name not in existing_columns:
            connection.execute(f"ALTER TABLE resources ADD COLUMN {name} {definition}")
    # Дополняем старые базы ключами импорта, сохраняя их записи.
    for table in ("resources", "bookings"):
        columns = {
            row["name"] for row in connection.execute(f"PRAGMA table_info({table})")
        }
        if "import_key" not in columns:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN import_key TEXT")
        connection.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_import_key ON {table}(import_key)"
        )
    connection.commit()
