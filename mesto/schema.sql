-- Схема локальной базы Roomly. IF NOT EXISTS делает создание таблиц повторяемым;
-- обновление столбцов существующих баз выполняется отдельно в db.init_db.
-- Внешние ключи поддерживают связи: историю комнаты нельзя случайно удалить отдельно от броней.
PRAGMA foreign_keys = ON;

-- Справочник переговорных и рабочих мест. Техническое имя resources сохранено для совместимости базы.
CREATE TABLE IF NOT EXISTS resources (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('room', 'desk')),
    capacity INTEGER NOT NULL CHECK (capacity >= 1),
    description TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    -- Уникальные ключи учебного набора и импорта защищают повторную загрузку от дубликатов.
    demo_key TEXT UNIQUE,
    import_key TEXT,
    -- Параметры обложки совпадают с VISUAL_DEFAULTS в visuals.py и именами полей редактора.
    visual_mode TEXT NOT NULL DEFAULT 'interior',
    interior_theme TEXT NOT NULL DEFAULT 'auto',
    table_size TEXT NOT NULL DEFAULT 'large',
    table_shape TEXT NOT NULL DEFAULT 'rounded',
    board_kind TEXT NOT NULL DEFAULT 'whiteboard',
    has_plants INTEGER NOT NULL DEFAULT 1,
    CHECK (kind != 'desk' OR capacity = 1)
);

-- Бронирования ссылаются на комнату; день хранится отдельно, границы времени — ISO-строками с московским смещением.
-- Пересечения и рабочее время проверяются в services.py внутри транзакции.
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    -- RESTRICT сохраняет историю: комнату с бронями нужно отключить, а не удалять.
    resource_id INTEGER NOT NULL REFERENCES resources(id) ON DELETE RESTRICT,
    organizer TEXT NOT NULL,
    contact TEXT NOT NULL,
    local_date TEXT NOT NULL,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    participants INTEGER NOT NULL CHECK (participants >= 1),
    purpose TEXT NOT NULL,
    -- В базе хранится confirmed/cancelled; состояния «сейчас» и «завершено» вычисляются по времени.
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'cancelled')),
    created_at TEXT NOT NULL,
    demo_key TEXT UNIQUE,
    import_key TEXT,
    CHECK (start_at < end_at)
);

-- Индекс помогает отбирать брони комнаты по дате, состоянию и времени.
CREATE INDEX IF NOT EXISTS bookings_resource_time
ON bookings(resource_id, local_date, status, start_at, end_at);

-- Нормализованные JPEG хранятся BLOB-данными внутри SQLite.
-- Три позиции slot и уникальная пара комната/позиция ограничивают число снимков.
CREATE TABLE IF NOT EXISTS resource_photos (
    id TEXT PRIMARY KEY NOT NULL,
    -- CASCADE удаляет фотографии вместе с комнатой при её удалении или полной очистке.
    resource_id INTEGER NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    slot INTEGER NOT NULL CHECK (slot IN (0, 1, 2)),
    mime_type TEXT NOT NULL,
    data BLOB NOT NULL,
    UNIQUE (resource_id, slot)
);
