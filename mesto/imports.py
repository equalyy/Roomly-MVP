# Импорт CSV из папки data или из загруженного пользователем файла.
# external_id связывает записи между файлами и позволяет повторять импорт без дубликатов.
# Ошибки собираются с номерами строк; ошибочный файл целиком откатывается.

import csv
from datetime import timedelta
from io import StringIO

from .db import get_db, write_transaction
from .services import ValidationError, now_moscow, save_booking, save_resource

RESOURCE_COLUMNS = {"external_id", "name", "kind", "capacity", "description", "active"}
BOOKING_COLUMNS = {
    "external_id",
    "resource_external_id",
    "organizer",
    "contact",
    "date",
    "day_offset",
    "start",
    "end",
    "participants",
    "purpose",
    "status",
}


# Ошибка всего импорта со списком понятных пользователю сообщений по строкам файла.
class ImportError(Exception):
    # Сохраняет список сообщений для страницы импорта.
    def __init__(self, errors):
        self.errors = errors


# Декодирует UTF-8, проверяет точный набор заголовков, структуру строк и external_id.
# Возвращает пары «номер строки, данные», чтобы последующие ошибки ссылались на исходный CSV.
def read_csv(content, kind):
    required = RESOURCE_COLUMNS if kind == "resources" else BOOKING_COLUMNS
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportError(["Сохраните файл в кодировке UTF-8."]) from None
    reader = csv.DictReader(StringIO(text, newline=""), strict=True)
    try:
        headers = reader.fieldnames or []
        if set(headers) != required or len(headers) != len(required):
            raise ImportError(
                [
                    "Неверные заголовки. Используйте CSV-шаблон для выбранного типа данных."
                ]
            )
        rows = []
        seen = set()
        errors = []
        for row in reader:
            line = reader.line_num
            if None in row or any(value is None for value in row.values()):
                errors.append(
                    f"Строка {line}: количество столбцов отличается от заголовка."
                )
                continue
            row = {key: value.strip() for key, value in row.items()}
            key = row["external_id"]
            if not key or len(key) > 100:
                errors.append(
                    f"Строка {line}: external_id обязателен, до 100 символов."
                )
            elif key in seen:
                errors.append(
                    f"Строка {line}: повтор external_id «{key}» внутри файла."
                )
            seen.add(key)
            rows.append((line, row))
        if not rows and not errors:
            errors.append(
                "Файл содержит только заголовок. Добавьте хотя бы одну запись."
            )
        if errors:
            raise ImportError(errors)
        return rows
    except csv.Error:
        raise ImportError(
            [
                f"Строка {reader.line_num}: некорректный CSV. Проверьте кавычки и разделители."
            ]
        ) from None


# Ищет запись по ключу импорта либо старому ключу учебного набора.
# Это позволяет повторно загрузить файл, сохраняя уже изменённые пользователем записи.
def existing_record(table, key):
    # Имена таблиц берутся только из фиксированных вариантов import_csv.
    return (
        get_db()
        .execute(
            f"SELECT id FROM {table} WHERE import_key=? OR (import_key IS NULL AND demo_key=?)",
            (key, key),
        )
        .fetchone()
    )


# Импортирует комнаты или связанные брони через общие функции services.py.
# Смещение day_offset переводится в дату, ошибки собираются и откатывают всю транзакцию.
def import_csv(content, kind):
    if kind not in ("resources", "bookings"):
        raise ImportError(["Выберите комнаты или бронирования."])
    rows = read_csv(content, kind)
    errors = []
    added = skipped = 0
    reference_day = now_moscow().date()
    # Вызовы save_resource/save_booking используют эту же транзакцию; любая ошибка отменит весь файл.
    with write_transaction() as db:
        for line, row in rows:
            existing = existing_record(kind, row["external_id"])
            if existing:
                db.execute(
                    f"UPDATE {kind} SET import_key=? WHERE id=?",
                    (row["external_id"], existing["id"]),
                )
                skipped += 1
                continue
            try:
                if kind == "resources":
                    if row["active"] not in ("0", "1"):
                        raise ValidationError(
                            {"active": "Активность указывается как 1 или 0."}
                        )
                    record_id = save_resource(row)
                else:
                    resource = existing_record("resources", row["resource_external_id"])
                    if resource is None:
                        raise ValidationError(
                            {
                                "resource_external_id": "Комната не найдена. Сначала импортируйте resources.csv."
                            }
                        )
                    if row["date"] and row["day_offset"]:
                        raise ValidationError(
                            {"date": "Заполните только date или day_offset."}
                        )
                    if row["day_offset"]:
                        try:
                            offset = int(row["day_offset"])
                            if str(offset) != row["day_offset"] or offset < 0:
                                raise ValueError
                            row["date"] = (
                                reference_day + timedelta(days=offset)
                            ).isoformat()
                        except (ValueError, OverflowError):
                            raise ValidationError(
                                {
                                    "day_offset": "Укажите целое неотрицательное смещение в днях."
                                }
                            ) from None
                    if row["status"] not in ("confirmed", "cancelled"):
                        raise ValidationError(
                            {"status": "Статус должен быть confirmed или cancelled."}
                        )
                    record_id = save_booking(
                        {**row, "resource_id": str(resource["id"])},
                        initial_status=row["status"],
                    )
                db.execute(
                    f"UPDATE {kind} SET import_key=? WHERE id=?",
                    (row["external_id"], record_id),
                )
                added += 1
            except ValidationError as error:
                errors.append(f"Строка {line}: " + " ".join(error.errors.values()))
        if errors:
            raise ImportError(errors)
    return added, skipped
