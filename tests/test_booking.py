# Проверки правил бронирования из services.py: пересечения, вместимость, время,
# отмена, редактирование, параллельные запросы и сохранение записей после перезапуска.

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import threading

import pytest

import mesto.services as services
from mesto import create_app
from mesto.db import get_db
from mesto.services import (
    ValidationError,
    booking_state,
    cancel_booking,
    now_moscow,
    save_booking,
    save_resource,
)


# Отклоняет пересекающиеся встречи и разрешает соседние интервалы без общего времени.
def test_overlap_and_adjacent(app, booking_form):
    with app.app_context():
        first = save_booking(booking_form)
        with pytest.raises(ValidationError) as failure:
            save_booking({**booking_form, "start": "10:30", "end": "11:30"})
        assert failure.value.status == 409
        assert "занят" in failure.value.errors["start"]
        adjacent = save_booking({**booking_form, "start": "11:00", "end": "12:00"})
        assert first != adjacent
        assert get_db().execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 2


# Проверяет отказ при числе участников выше вместимости комнаты.
def test_capacity(app, booking_form):
    with app.app_context():
        with pytest.raises(ValidationError) as failure:
            save_booking({**booking_form, "participants": "5"})
        assert "Вместимость" in failure.value.errors["participants"]
        assert get_db().execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 0


# Параметризованные ошибочные формы должны выдавать нужное поле ошибки без изменения базы.
@pytest.mark.parametrize(
    "change, field",
    [
        ({"start": "07:30"}, "start"),
        ({"end": "20:30"}, "end"),
        ({"start": "10:15"}, "start"),
        ({"end": "11:10"}, "end"),
        ({"start": "11:00", "end": "11:00"}, "end"),
        ({"start": "12:00", "end": "11:00"}, "end"),
        ({"date": "2020-01-01"}, "start"),
        ({"date": "2027-02-30"}, "date"),
        ({"date": "10000-01-01"}, "date"),
        ({"date": "20270101"}, "date"),
        ({"participants": "0"}, "participants"),
        ({"participants": "1.5"}, "participants"),
        ({"participants": "-1"}, "participants"),
        ({"organizer": "   "}, "organizer"),
        ({"contact": ""}, "contact"),
        ({"purpose": ""}, "purpose"),
        ({"resource_id": "99"}, "resource_id"),
    ],
)
def test_invalid_input_preserves_data(app, booking_form, change, field):
    with app.app_context():
        with pytest.raises(ValidationError) as failure:
            save_booking({**booking_form, **change})
        assert field in failure.value.errors
        assert get_db().execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 0


# После отмены время освобождается, а повторная отмена не создаёт побочных изменений.
def test_cancel_frees_interval_and_is_idempotent(app, booking_form):
    with app.app_context():
        first = save_booking(booking_form)
        cancel_booking(first)
        cancel_booking(first)
        second = save_booking(booking_form)
        assert first != second
        assert (
            get_db()
            .execute("SELECT status FROM bookings WHERE id=?", (first,))
            .fetchone()[0]
            == "cancelled"
        )


# Редактирование исключает свою запись из пересечений и сохраняет исходную бронь при конфликте.
def test_edit_excludes_self_and_preserves_original_on_conflict(app, booking_form):
    with app.app_context():
        first = save_booking(booking_form)
        save_booking(booking_form, first)
        save_booking({**booking_form, "start": "11:00", "end": "12:00"})
        with pytest.raises(ValidationError):
            save_booking(
                {**booking_form, "end": "11:30", "purpose": "Не должно сохраниться"},
                first,
            )
        row = get_db().execute("SELECT * FROM bookings WHERE id=?", (first,)).fetchone()
        assert row["end_at"][11:16] == "11:00"
        assert row["purpose"] == booking_form["purpose"]
        save_booking({**booking_form, "start": "12:00", "end": "13:00"}, first)
        assert get_db().execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 2


# Две попытки занять один интервал выполняются параллельно; сохраниться должна только одна.
def test_parallel_bookings_one_conflict(app, booking_form):
    barrier = threading.Barrier(2)

    # Открывает отдельный контекст и соединение для каждой параллельной попытки бронирования.
    def reserve():
        with app.app_context():
            barrier.wait(timeout=5)
            try:
                save_booking(booking_form)
                return "success"
            except ValidationError as error:
                return error.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: reserve(), range(2)))
    assert sorted(map(str, outcomes)) == ["409", "success"]
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1


# Повторно создаёт приложение с той же базой и проверяет сохранённые записи.
def test_restart_persists(app, booking_form):
    with app.app_context():
        booking_id = save_booking(booking_form)
    reopened = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-only-key",
            "DATABASE": app.config["DATABASE"],
        }
    )
    with reopened.app_context():
        row = (
            get_db()
            .execute("SELECT * FROM bookings WHERE id=?", (booking_id,))
            .fetchone()
        )
        assert row["organizer"] == booking_form["organizer"]
        assert row["start_at"].endswith("+03:00")
        assert booking_state(row) == ("upcoming", "Предстоит")


# Проверяет запрет брони отключённой комнаты и опасного уменьшения её вместимости.
def test_inactive_resource_and_capacity_reduction(app, booking_form):
    with app.app_context():
        save_booking(booking_form)
        resource = {
            "name": "Тест",
            "kind": "room",
            "capacity": "3",
            "description": "Описание",
            "active": "1",
        }
        with pytest.raises(ValidationError):
            save_resource(resource, 1)
        save_resource({**resource, "capacity": "4", "active": "0"}, 1)
        with pytest.raises(ValidationError) as failure:
            save_booking({**booking_form, "start": "12:00", "end": "13:00"})
        assert "недоступна" in failure.value.errors["resource_id"]


# Рабочее место допускает ровно одного человека, остальные значения отклоняются.
def test_desk_capacity_is_one(app):
    with app.app_context():
        with pytest.raises(ValidationError) as failure:
            save_resource(
                {
                    "name": "Место",
                    "kind": "desk",
                    "capacity": "2",
                    "description": "Тест",
                    "active": "1",
                }
            )
        assert "capacity" in failure.value.errors


# Проверяет бронирование на допустимых границах рабочего дня.
def test_boundary_working_hours(app, booking_form):
    with app.app_context():
        booking_id = save_booking({**booking_form, "start": "08:00", "end": "20:00"})
        assert booking_id


# Проверяет запрет изменения уже начавшейся либо отменённой брони.
def test_started_and_cancelled_cannot_edit(app, booking_form):
    with app.app_context():
        booking_id = save_booking(booking_form)
        cancel_booking(booking_id)
        with pytest.raises(ValidationError):
            save_booking(booking_form, booking_id)
        yesterday = now_moscow() - timedelta(days=1)
        db = get_db()
        db.execute(
            "UPDATE bookings SET status='confirmed',start_at=?,end_at=? WHERE id=?",
            (
                yesterday.isoformat(),
                (yesterday + timedelta(hours=1)).isoformat(),
                booking_id,
            ),
        )
        db.commit()
        with pytest.raises(ValidationError):
            save_booking(booking_form, booking_id)
        with pytest.raises(ValidationError):
            cancel_booking(booking_id)
        assert booking_state(
            db.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone()
        ) == ("finished", "Завершено")


# Подменяет часы и проверяет статус текущей встречи, запреты правки и отмены.
def test_ongoing_status_and_change_restrictions(app, booking_form, monkeypatch):
    with app.app_context():
        booking_id = save_booking(booking_form)
        during_meeting = datetime.fromisoformat(
            booking_form["date"] + "T10:30:00+03:00"
        )
        monkeypatch.setattr(services, "now_moscow", lambda: during_meeting)
        booking = (
            get_db()
            .execute("SELECT * FROM bookings WHERE id=?", (booking_id,))
            .fetchone()
        )
        assert booking_state(booking) == ("ongoing", "Сейчас")
        with pytest.raises(ValidationError):
            cancel_booking(booking_id)
        with pytest.raises(ValidationError):
            save_booking({**booking_form, "start": "12:00", "end": "13:00"}, booking_id)
