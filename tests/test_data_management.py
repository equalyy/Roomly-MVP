# Проверки выгрузки и полной очистки: состав архива, защита CSV, фильтры,
# CSRF, одноразовое подтверждение и обязательные три секунды ожидания перед удалением.

import csv
from io import BytesIO, StringIO
import json
import sqlite3
from zipfile import ZipFile

import pytest

from mesto.db import get_db
from mesto.exports import clear_saved_data, csv_content
from mesto.services import cancel_booking, save_booking
from mesto import views


# Создаёт сессию тестового браузера и достаёт её CSRF-токен.
def csrf(client):
    client.get("/data")
    with client.session_transaction() as session:
        return session["csrf_token"]


# Возвращает число комнат и бронирований для сравнения до и после операции.
def counts(app):
    with app.app_context():
        db = get_db()
        return (
            db.execute("SELECT COUNT(*) FROM resources").fetchone()[0],
            db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0],
        )


# Проверяет состав ZIP, полноту записей и точное сохранение пользовательского текста в JSON.
def test_export_preserves_all_data_and_json_values(app, booking_form):
    purpose = "=SUM(1,2)\nТекст"
    with app.app_context():
        booking_id = save_booking(
            {**booking_form, "purpose": purpose, "contact": "+79990000000"}
        )
        cancel_booking(booking_id)
        get_db().execute("UPDATE resources SET active=0 WHERE id=2")
        get_db().commit()
    client = app.test_client()
    response = client.get("/data/export")
    assert response.status_code == 200
    assert "attachment" in response.headers["Content-Disposition"]
    with ZipFile(BytesIO(response.data)) as archive:
        assert set(archive.namelist()) == {"rooms.csv", "bookings.csv", "data.json"}
        payload = json.loads(archive.read("data.json"))
        assert len(payload["rooms"]) == 2
        assert payload["rooms"][1]["active"] == 0
        assert payload["bookings"][0]["status"] == "cancelled"
        assert payload["bookings"][0]["purpose"] == purpose
        assert payload["bookings"][0]["resource_id"] == payload["rooms"][0]["id"]
        assert payload["timezone"] == "Europe/Moscow"
        rows = list(
            csv.DictReader(StringIO(archive.read("bookings.csv").decode("utf-8-sig")))
        )
        assert rows[0]["Цель"] == "'" + purpose
        assert rows[0]["Контакт"] == "'+79990000000"
        assert rows[0]["Состояние"] == "Отменено"
    assert counts(app) == (2, 1)


# Проверяет экранирование строк, которые Excel мог бы принять за формулы.
@pytest.mark.parametrize(
    "value", ["=1+1", "+1", "-1", "@SUM(A1)", "  =1", "\tvalue", "\rvalue", "\nvalue"]
)
def test_csv_formula_escaping(value):
    content = csv_content([{"value": value}], [("value", "Значение")])
    rows = list(csv.DictReader(StringIO(content.decode("utf-8-sig"))))
    assert rows[0]["Значение"] == "'" + value


# Одинаковые фильтры должны возвращать одни и те же записи в журнале и CSV.
def test_filtered_export_matches_journal(app, booking_form):
    with app.app_context():
        first = save_booking(booking_form)
        second = save_booking({**booking_form, "start": "11:00", "end": "12:00"})
        cancel_booking(second)
    client = app.test_client()
    query = {
        "from_date": booking_form["date"],
        "to_date": booking_form["date"],
        "resource_id": "1",
        "status": "cancelled",
        "q": booking_form["organizer"],
    }
    response = client.get("/bookings/export", query_string=query)
    assert response.status_code == 200
    rows = list(csv.DictReader(StringIO(response.data.decode("utf-8-sig"))))
    assert [row["ID бронирования"] for row in rows] == [str(second)]
    assert str(first) != rows[0]["ID бронирования"]
    assert client.get("/bookings/export?from_date=invalid").status_code == 400
    assert (
        client.get("/bookings/export?status=ongoing")
        .data.decode("utf-8-sig")
        .count("\n")
        == 1
    )


# Проверяет обязательность CSRF, токена подтверждения и серверной задержки перед очисткой.
def test_clear_requires_csrf_confirmation_and_three_seconds(
    app, booking_form, monkeypatch
):
    with app.app_context():
        save_booking(booking_form)
    client = app.test_client()
    assert client.get("/data/clear").status_code == 405
    assert client.post("/data/clear/prepare").status_code == 400
    clock = [1_800_000_000.0]
    monkeypatch.setattr(views.time, "time", lambda: clock[0])
    # Начинаем новую сессию браузера с тем же подменённым временем, что у подтверждения.
    client = app.test_client()
    token = csrf(client)
    assert client.post("/data/clear", data={"csrf_token": token}).status_code == 400
    response = client.post("/data/clear/prepare", data={"csrf_token": token})
    assert response.json["delay_ms"] == 3000
    fields = {"csrf_token": token, "confirmation_token": response.json["token"]}
    assert client.post("/data/clear", data=fields).status_code == 400
    clock[0] = 1_800_000_002.999
    assert client.post("/data/clear", data=fields).status_code == 400
    assert counts(app) == (2, 1)
    clock[0] = 1_800_000_003.0
    response = client.post("/data/clear", data=fields, follow_redirects=True)
    assert response.status_code == 200
    assert "Все бронирования и комнаты удалены" in response.text
    assert counts(app) == (0, 0)
    assert client.post("/data/clear", data=fields).status_code == 400
    with ZipFile(BytesIO(client.get("/data/export").data)) as archive:
        payload = json.loads(archive.read("data.json"))
        assert payload["rooms"] == payload["bookings"] == []


# Повторное открытие подтверждения заменяет токен и делает старый запрос недействительным.
def test_new_confirmation_invalidates_old_one(app, monkeypatch):
    client = app.test_client()
    clock = [1_800_000_000.0]
    monkeypatch.setattr(views.time, "time", lambda: clock[0])
    token = csrf(client)
    first = client.post("/data/clear/prepare", data={"csrf_token": token}).json["token"]
    clock[0] = 1_800_000_004.0
    client.post("/data/clear/prepare", data={"csrf_token": token})
    assert (
        client.post(
            "/data/clear", data={"csrf_token": token, "confirmation_token": first}
        ).status_code
        == 400
    )
    assert counts(app) == (2, 0)


# Искусственная ошибка удаления комнат должна откатить также уже выполненное удаление броней.
def test_clear_rolls_back_if_second_delete_fails(app, booking_form):
    with app.app_context():
        save_booking(booking_form)
        get_db().execute(
            "CREATE TRIGGER prevent_delete BEFORE DELETE ON resources BEGIN SELECT RAISE(ABORT, 'test failure'); END"
        )
        get_db().commit()
        with pytest.raises(sqlite3.IntegrityError):
            clear_saved_data()
    assert counts(app) == (2, 1)


# Проверяет пользовательское название раздела «Комнаты» вместо прежней терминологии.
def test_ui_uses_rooms_label(app):
    client = app.test_client()
    for path in [
        "/",
        "/resources",
        "/resources/new",
        "/bookings",
        "/bookings/new",
        "/calendar",
        "/import",
        "/data",
    ]:
        response = client.get(path)
        assert response.status_code == 200
        assert "Ресурс" not in response.text
        assert "ресурс" not in response.text
        assert "Комнаты" in response.text
