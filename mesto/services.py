# Правила предметной области: проверка полей, времени, вместимости и пересечений.
# Сюда обращаются и веб-формы, и импорт CSV, чтобы использовать одинаковые ограничения.
# Здесь же рассчитывается московское время и отображаемое состояние брони.

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .db import write_transaction

# Рабочее время трактуется в одном часовом поясе независимо от настроек компьютера.
MOSCOW = ZoneInfo("Europe/Moscow")
# Последнее значение 20:00 используется только как конец брони, поэтому формы берут срезы списка.
TIME_SLOTS = [
    f"{hour:02d}:{minute:02d}"
    for hour in range(8, 21)
    for minute in (0, 30)
    if hour < 20 or minute == 0
]


# Ошибка проверки данных с сообщениями по именам полей и HTTP-статусом.
# Веб-слой показывает эти сообщения рядом с соответствующими полями формы.
class ValidationError(Exception):
    # Запоминает словарь ошибок и код ответа; обычные ошибки формы имеют статус 422.
    def __init__(self, errors, status=422):
        self.errors = errors
        self.status = status


# Единый источник текущего времени с часовым поясом Europe/Moscow.
def now_moscow():
    return datetime.now(MOSCOW)


# Начальные значения формы: завтра, с 10:00 до 11:00, один участник.
def default_interval():
    day = now_moscow().date() + timedelta(days=1)
    return {
        "date": day.isoformat(),
        "start": "10:00",
        "end": "11:00",
        "participants": "1",
    }


# Убирает пробелы по краям, проверяет обязательность текста и максимальную длину.
# Сообщение добавляется в общий словарь, чтобы показать несколько ошибок за один ответ.
def text_field(form, name, label, errors, maximum):
    value = str(form.get(name, "")).strip()
    if not value:
        errors[name] = f"Укажите {label}."
    elif len(value) > maximum:
        errors[name] = f"Допустимо до {maximum} символов."
    return value


# Принимает только положительное целое в заданном диапазоне.
# Проверка обратного преобразования отклоняет нестандартные записи числа вроде «01».
def positive_integer(form, name, errors, maximum=9223372036854775807):
    raw = str(form.get(name, "")).strip()
    try:
        value = int(raw)
        if str(value) != raw or not 1 <= value <= maximum:
            raise ValueError
        return value
    except (ValueError, TypeError):
        errors[name] = f"Введите целое число от 1 до {maximum}."
        return None


# Проверяет дату, будущий старт, шаг 30 минут и рабочее окно 08:00–20:00.
# Возвращает дату и границы интервала в ISO-формате с московским часовым поясом.
def parse_interval(form):
    errors = {}
    try:
        raw_day = form.get("date", "")
        day = date.fromisoformat(raw_day)
        if day.isoformat() != raw_day:
            raise ValueError
    except (ValueError, TypeError):
        errors["date"] = "Укажите корректную дату в формате ГГГГ-ММ-ДД."
        day = None
    start = form.get("start", "")
    end = form.get("end", "")
    if start not in TIME_SLOTS[:-1]:
        errors["start"] = "Начало с 08:00 до 19:30, шаг 30 минут."
    if end not in TIME_SLOTS[1:]:
        errors["end"] = "Окончание с 08:30 до 20:00, шаг 30 минут."
    participants = positive_integer(form, "participants", errors)
    if not errors:
        start_at = datetime.combine(day, time.fromisoformat(start), MOSCOW)
        end_at = datetime.combine(day, time.fromisoformat(end), MOSCOW)
        if start_at >= end_at:
            errors["end"] = "Окончание должно быть позже начала в этот же день."
        if start_at <= now_moscow():
            errors["start"] = "Выберите время начала в будущем (МСК)."
    if errors:
        raise ValidationError(errors)
    return day.isoformat(), start_at.isoformat(), end_at.isoformat(), participants


# Создаёт либо обновляет комнату или рабочее место, проверяя поля и вместимость.
# Данные комнаты, интерьер и фотографии сохраняются в одной транзакции.
def save_resource(form, resource_id=None, *, photos=(), remove_photos=()):
    from .visuals import prepare_photos, save_visuals

    errors = {}
    name = text_field(form, "name", "название", errors, 100)
    description = text_field(form, "description", "описание", errors, 1000)
    kind = form.get("kind")
    if kind not in ("room", "desk"):
        errors["kind"] = "Выберите тип комнаты."
    capacity = positive_integer(form, "capacity", errors)
    if kind == "desk" and capacity != 1:
        errors["capacity"] = "Вместимость рабочего места — 1 человек."
    if errors:
        raise ValidationError(errors)
    new_photos = prepare_photos(photos)
    active = int(form.get("active") == "1")
    with write_transaction() as db:
        original = None
        if resource_id is not None:
            original = db.execute(
                "SELECT * FROM resources WHERE id=?", (resource_id,)
            ).fetchone()
            if original is None:
                raise ValidationError(
                    {"form": "Комната уже удалена. Обновите список комнат."}, 409
                )
            occupied = db.execute(
                "SELECT 1 FROM bookings WHERE resource_id=? AND status='confirmed' AND end_at>? AND participants>?",
                (resource_id, now_moscow().isoformat(), capacity),
            ).fetchone()
            if occupied:
                raise ValidationError(
                    {"capacity": "Существующая бронь требует большей вместимости."}
                )
            db.execute(
                "UPDATE resources SET name=?, kind=?, capacity=?, description=?, active=? WHERE id=?",
                (name, kind, capacity, description, active, resource_id),
            )
        else:
            resource_id = db.execute(
                "INSERT INTO resources (name, kind, capacity, description, active) VALUES (?, ?, ?, ?, ?)",
                (name, kind, capacity, description, active),
            ).lastrowid
        save_visuals(db, resource_id, form, original, new_photos, remove_photos)
        return resource_id


# Проверяет доступность комнаты, число участников и пересечение интервалов.
# Создание или изменение выполняется под блокировкой записи, исключая двойную бронь при гонке.
def save_booking(form, booking_id=None, *, initial_status="confirmed"):
    if booking_id is not None and initial_status != "confirmed":
        raise ValidationError(
            {"status": "Отмена существующей брони выполняется отдельным действием."}
        )
    if initial_status not in ("confirmed", "cancelled"):
        raise ValidationError(
            {"status": "Выберите действующее или отменённое бронирование."}
        )
    errors = {}
    organizer = text_field(form, "organizer", "имя инициатора", errors, 100)
    contact = text_field(form, "contact", "контакт (телефон или email)", errors, 150)
    purpose = text_field(form, "purpose", "цель бронирования", errors, 500)
    resource_id = positive_integer(form, "resource_id", errors, 2147483647)
    if errors:
        raise ValidationError(errors)
    with write_transaction() as db:
        local_date, start_at, end_at, participants = parse_interval(form)
        if booking_id is not None:
            original = db.execute(
                "SELECT * FROM bookings WHERE id=?", (booking_id,)
            ).fetchone()
            if (
                not original
                or original["status"] != "confirmed"
                or original["start_at"] <= now_moscow().isoformat()
            ):
                raise ValidationError(
                    {
                        "form": "Можно изменить только предстоящее действующее бронирование."
                    },
                    409,
                )
        resource = db.execute(
            "SELECT * FROM resources WHERE id=?", (resource_id,)
        ).fetchone()
        if not resource or not resource["active"]:
            raise ValidationError(
                {"resource_id": "Комната недоступна для бронирования."}
            )
        if participants > resource["capacity"]:
            raise ValidationError(
                {"participants": f"Вместимость комнаты — {resource['capacity']} чел."}
            )
        # Строгие сравнения разрешают стык встреч: конец одной может совпасть с началом другой.
        # При редактировании исключаем саму бронь по booking_id, чтобы она не конфликтовала с собой.
        conflict = db.execute(
            "SELECT id FROM bookings WHERE resource_id=? AND status='confirmed' AND start_at<? AND end_at>? AND id!=?",
            (resource_id, end_at, start_at, booking_id or -1),
        ).fetchone()
        if conflict and initial_status == "confirmed":
            raise ValidationError(
                {
                    "start": "Комната уже занята в этом интервале. Выберите другое время."
                },
                409,
            )
        fields = (
            resource_id,
            organizer,
            contact,
            local_date,
            start_at,
            end_at,
            participants,
            purpose,
        )
        if booking_id is None:
            booking_id = db.execute(
                "INSERT INTO bookings (resource_id, organizer, contact, local_date, start_at, end_at, participants, purpose, created_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*fields, now_moscow().isoformat(), initial_status),
            ).lastrowid
        else:
            db.execute(
                "UPDATE bookings SET resource_id=?, organizer=?, contact=?, local_date=?, start_at=?, end_at=?, participants=?, purpose=? WHERE id=?",
                (*fields, booking_id),
            )
        return booking_id


# Отменяет только предстоящую действующую бронь. Повторная отмена безопасна,
# а отменённая запись остаётся в истории и больше не занимает время.
def cancel_booking(booking_id):
    with write_transaction() as db:
        booking = db.execute(
            "SELECT * FROM bookings WHERE id=?", (booking_id,)
        ).fetchone()
        if not booking:
            raise ValidationError({"form": "Бронирование не найдено."}, 404)
        if booking["status"] == "cancelled":
            return
        if booking["start_at"] <= now_moscow().isoformat():
            raise ValidationError(
                {"form": "Начавшееся или завершённое бронирование отменить нельзя."},
                409,
            )
        db.execute("UPDATE bookings SET status='cancelled' WHERE id=?", (booking_id,))


# Вычисляет состояние для интерфейса: отменена, завершена, идёт сейчас или предстоит.
# Возвращает техническое имя CSS-класса и русскую подпись.
def booking_state(booking):
    if booking["status"] == "cancelled":
        return "cancelled", "Отменено"
    if booking["end_at"] <= now_moscow().isoformat():
        return "finished", "Завершено"
    if booking["start_at"] <= now_moscow().isoformat():
        return "ongoing", "Сейчас"
    return "upcoming", "Предстоит"
