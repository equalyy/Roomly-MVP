# Выгрузка комнат, бронирований и фотографий в ZIP, а журнала — в CSV.
# Здесь также выполняется атомарная очистка базы; подтверждение и таймер проверяются во views.py.

import csv
from io import BytesIO, StringIO
import json
from zipfile import ZIP_DEFLATED, ZipFile

from .db import write_transaction
from .services import booking_state, now_moscow

# Пары «поле базы, русская подпись» задают порядок и заголовки экспортируемых CSV.
ROOM_COLUMNS = [
    ("id", "ID комнаты"),
    ("name", "Название"),
    ("kind", "Тип"),
    ("capacity", "Вместимость"),
    ("description", "Описание"),
    ("active", "Активность (1/0)"),
]
BOOKING_COLUMNS = [
    ("id", "ID бронирования"),
    ("resource_id", "ID комнаты"),
    ("resource_name", "Комната"),
    ("organizer", "Инициатор"),
    ("contact", "Контакт"),
    ("local_date", "Дата"),
    ("start_at", "Начало, МСК"),
    ("end_at", "Окончание, МСК"),
    ("participants", "Участники"),
    ("purpose", "Цель"),
    ("status", "Состояние"),
    ("created_at", "Создано, МСК"),
]


# Создаёт CSV с русскими заголовками и UTF-8 BOM для табличных редакторов.
# Опасные текстовые значения экранируются апострофом, чтобы не исполняться как формулы.
def csv_content(rows, columns):
    stream = StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow([label for key, label in columns])
    for row in rows:
        values = []
        for key, label in columns:
            value = row[key]
            if key == "status":
                value = booking_state(row)[1]
            elif key == "kind":
                value = {"room": "Переговорная", "desk": "Рабочее место"}[value]
            if isinstance(value, str) and (
                value.lstrip().startswith(("=", "+", "-", "@"))
                or value.startswith(("\t", "\r", "\n"))
            ):
                value = "'" + value
            values.append(value)
        writer.writerow(values)
    return stream.getvalue().encode("utf-8-sig")


# Читает согласованный снимок всех таблиц и формирует ZIP в памяти.
# Внутри находятся rooms.csv, bookings.csv, исходные данные JSON и файлы фотографий.
def create_export_archive():
    # Все таблицы читаются из одного снимка, даже при одновременном изменении или очистке.
    with write_transaction() as db:
        rooms = [dict(row) for row in db.execute("SELECT * FROM resources ORDER BY id")]
        bookings = [
            dict(row) for row in db.execute("SELECT * FROM bookings ORDER BY id")
        ]
        photos = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM resource_photos ORDER BY resource_id, slot"
            )
        ]
    names = {room["id"]: room["name"] for room in rooms}
    csv_bookings = [
        {**booking, "resource_name": names[booking["resource_id"]]}
        for booking in bookings
    ]
    payload = {
        "format_version": 2,
        "exported_at": now_moscow().isoformat(),
        "timezone": "Europe/Moscow",
        "rooms": rooms,
        "bookings": bookings,
        "photos": [
            {
                "id": photo["id"],
                "resource_id": photo["resource_id"],
                "slot": photo["slot"],
                "mime_type": photo["mime_type"],
                "file": f"photos/{photo['id']}.jpg",
            }
            for photo in photos
        ],
    }
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        archive.writestr("rooms.csv", csv_content(rooms, ROOM_COLUMNS))
        archive.writestr("bookings.csv", csv_content(csv_bookings, BOOKING_COLUMNS))
        for photo in photos:
            archive.writestr(f"photos/{photo['id']}.jpg", photo["data"])
        archive.writestr(
            "data.json",
            json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
        )
    stream.seek(0)
    return stream


# В одной транзакции удаляет сначала брони, затем комнаты; фотографии удаляются каскадно.
# При ошибке обе операции откатываются вместе.
def clear_saved_data():
    with write_transaction() as db:
        db.execute("DELETE FROM bookings")
        db.execute("DELETE FROM resources")
