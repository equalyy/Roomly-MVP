# Проверки страниц и действий через тестовый HTTP-клиент Flask.
# Проверяются формы, CSRF, поиск, календарь, экранирование текста и учебные данные.

import re

from mesto.db import get_db
from mesto.demo import seed_demo
from mesto.services import cancel_booking, save_booking


# Открывает страницу, чтобы создать сессию, и возвращает токен для тестовых POST-запросов.
def csrf(client, path="/"):
    response = client.get(path)
    assert response.status_code == 200
    with client.session_transaction() as session:
        return session["csrf_token"]


# Проверяет основные страницы, русский язык, защитные заголовки и запрет POST без CSRF.
def test_pages_and_security(app):
    client = app.test_client()
    for path in [
        "/",
        "/resources",
        "/calendar",
        "/bookings",
        "/resources/new",
        "/bookings/new",
    ]:
        response = client.get(path)
        assert response.status_code == 200
        assert '<html lang="ru">' in response.text
        assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert client.get("/missing").status_code == 404
    assert client.post("/resources/1/delete").status_code == 400
    assert client.get("/resources/1/delete").status_code == 405


# Проходит создание, изменение и отмену брони через HTTP-формы и проверяет результат.
def test_create_edit_cancel_through_http(app, booking_form):
    client = app.test_client()
    token = csrf(client)
    response = client.post("/bookings/new", data={**booking_form, "csrf_token": token})
    assert response.status_code == 302
    detail = client.get(response.location)
    assert "Учебная встреча" in detail.text
    assert "Предстоит" in detail.text
    response = client.post(
        "/bookings/1/edit",
        data={**booking_form, "purpose": "Обновлённая цель", "csrf_token": token},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "Обновлённая цель" in response.text
    response = client.post(
        "/bookings/1/cancel", data={"csrf_token": token}, follow_redirects=True
    )
    assert "Отменено" in response.text
    assert client.get("/bookings/1/edit").status_code == 302


# Проверяет статусы и сообщения при пересечении встреч и превышении вместимости.
def test_http_conflict_and_field_errors(app, booking_form):
    client = app.test_client()
    token = csrf(client)
    client.post("/bookings/new", data={**booking_form, "csrf_token": token})
    response = client.post(
        "/bookings/new",
        data={**booking_form, "start": "10:30", "end": "11:30", "csrf_token": token},
    )
    assert response.status_code == 409
    assert "Комната уже занята" in response.text
    assert 'aria-invalid="true"' in response.text
    invalid = client.post(
        "/bookings/new", data={**booking_form, "participants": "5", "csrf_token": token}
    )
    assert invalid.status_code == 422
    assert "Вместимость комнаты" in invalid.text


# Проверяет фильтр доступности по числу участников и освобождение комнаты после отмены.
def test_search_capacity_availability_and_cancel(app, booking_form):
    client = app.test_client()
    with app.app_context():
        booking_id = save_booking(booking_form)
    query = {key: booking_form[key] for key in ("date", "start", "end", "participants")}
    query.update(kind="all", only_available="1")
    response = client.get("/", query_string=query)
    assert "Подходящих пространств пока нет" in response.text
    query["participants"] = "5"
    assert "Подходящих пространств пока нет" in client.get("/", query_string=query).text
    with app.app_context():
        cancel_booking(booking_id)
    query["participants"] = "4"
    assert "Забронировать" in client.get("/", query_string=query).text


# Проверяет создание, правку и удаление комнат, а также защиту истории бронирований.
def test_resource_crud_and_referential_integrity(app, booking_form):
    client = app.test_client()
    token = csrf(client)
    form = {
        "csrf_token": token,
        "name": "Новая комната",
        "kind": "room",
        "capacity": "3",
        "description": "Описание",
        "active": "1",
    }
    response = client.post("/resources/new", data=form, follow_redirects=True)
    assert "Новая комната" in response.text
    client.post("/resources/3/edit", data={**form, "name": "Другое название"})
    assert "Другое название" in client.get("/resources").text
    client.post("/resources/3/delete", data={"csrf_token": token})
    assert "Другое название" not in client.get("/resources").text
    with app.app_context():
        save_booking(booking_form)
    response = client.post(
        "/resources/1/delete", data={"csrf_token": token}, follow_redirects=True
    )
    assert "У комнаты есть бронирования" in response.text
    assert "Тестовая комната" in response.text


# Убеждается, что введённая HTML-разметка показывается текстом и не становится исполняемым кодом.
def test_user_html_is_escaped(app, booking_form):
    client = app.test_client()
    with app.app_context():
        booking_id = save_booking(
            {**booking_form, "purpose": "<script>alert(1)</script>"}
        )
    response = client.get(f"/bookings/{booking_id}")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
    assert "<script>alert(1)</script>" not in response.text


# Проверяет отбор записей в журнале и отображение брони в календарной сетке.
def test_journal_and_calendar_filters(app, booking_form):
    client = app.test_client()
    with app.app_context():
        booking_id = save_booking(booking_form)
    response = client.get("/calendar", query_string={"date": booking_form["date"]})
    assert response.status_code == 200
    assert re.search(r'colspan="2"\s+class="calendar-cell reserved"', response.text)
    assert "Тестовый инициатор" in response.text
    query = {
        "from_date": booking_form["date"],
        "to_date": booking_form["date"],
        "status": "upcoming",
        "resource_id": "1",
    }
    response = client.get("/bookings", query_string=query)
    assert "Учебная встреча" in response.text
    assert (
        "Записей пока нет"
        in client.get("/bookings", query_string={**query, "status": "cancelled"}).text
    )
    with app.app_context():
        cancel_booking(booking_id)
    assert (
        "Учебная встреча"
        in client.get("/bookings", query_string={**query, "status": "cancelled"}).text
    )
    assert (
        "calendar-cell reserved"
        not in client.get("/calendar", query_string={"date": booking_form["date"]}).text
    )
    assert "Выберите корректную дату" in client.get("/calendar?date=invalid").text


# Проверяет объём учебного набора и отсутствие дублей при повторной загрузке.
def test_demo_counts_and_idempotence(app):
    with app.app_context():
        assert seed_demo() == (8, 15)
        db = get_db()
        resources = db.execute(
            "SELECT kind,COUNT(*) AS n FROM resources WHERE demo_key IS NOT NULL GROUP BY kind"
        ).fetchall()
        assert {r["kind"]: r["n"] for r in resources} == {"room": 3, "desk": 5}
        assert (
            db.execute("SELECT COUNT(DISTINCT local_date) FROM bookings").fetchone()[0]
            == 3
        )
        assert seed_demo() == (0, 0)
        assert db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 15
