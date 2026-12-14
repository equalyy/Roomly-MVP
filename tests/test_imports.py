# Проверки импорта CSV: формат, повторная загрузка, связи между файлами
# и откат всего файла при ошибке. Дополнительно проверяется миграция старой базы.

import csv
from io import BytesIO, StringIO
from pathlib import Path

import pytest

from mesto import create_app
from mesto.db import get_db
from mesto.demo import seed_demo
from mesto.imports import ImportError, import_csv
from mesto.services import save_booking

DATA = Path(__file__).resolve().parents[1] / "data"


# Создаёт небольшой CSV в памяти для изолированных сценариев импорта.
def csv_bytes(headers, rows):
    stream = StringIO()
    writer = csv.DictWriter(stream, fieldnames=headers)
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


# Подставляет стандартные заголовки CSV комнат к переданным тестовым строкам.
def resource_file(*rows):
    defaults = {
        "external_id": "custom-room",
        "name": "Своя комната",
        "kind": "room",
        "capacity": "4",
        "description": "Свои данные",
        "active": "1",
    }
    return csv_bytes(list(defaults), [{**defaults, **row} for row in rows])


# Проверяет загрузку учебных файлов и сохранение числа записей при повторном импорте.
def test_sample_data_and_repeat(app):
    with app.app_context():
        assert import_csv((DATA / "resources.csv").read_bytes(), "resources") == (8, 0)
        assert import_csv((DATA / "bookings.csv").read_bytes(), "bookings") == (15, 0)
        assert import_csv((DATA / "resources.csv").read_bytes(), "resources") == (0, 8)
        assert import_csv((DATA / "bookings.csv").read_bytes(), "bookings") == (0, 15)
        assert get_db().execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 15


# Уже добавленный учебный набор распознаётся по ключам и не дублируется импортом CSV.
def test_samples_match_preexisting_demo(app):
    with app.app_context():
        seed_demo()
        assert import_csv((DATA / "resources.csv").read_bytes(), "resources") == (0, 8)
        assert import_csv((DATA / "bookings.csv").read_bytes(), "bookings") == (0, 15)
        assert get_db().execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 15


# Ошибка одной комнаты откатывает файл целиком и содержит номер проблемной строки.
def test_resource_import_rollback_and_row_errors(app):
    with app.app_context():
        with pytest.raises(ImportError) as error:
            import_csv(
                resource_file({}, {"external_id": "bad", "capacity": "0"}), "resources"
            )
        assert "Строка 3" in error.value.errors[0]
        assert get_db().execute("SELECT COUNT(*) FROM resources").fetchone()[0] == 2


# Проверяет отказы при повторяющихся external_id и неподдерживаемой кодировке.
def test_duplicates_and_encoding(app):
    with app.app_context():
        with pytest.raises(ImportError):
            import_csv(resource_file({}, {}), "resources")
        for value in [
            b"\xff\xfe",
            b"wrong,headers\na,b",
            (DATA / "resources-template.csv").read_bytes(),
        ]:
            with pytest.raises(ImportError):
                import_csv(value, "resources")


# Конфликт действующей встречи откатывает импорт; отменённая встреча время не занимает.
def test_booking_conflicts_rollback_whole_file(app, booking_form):
    with app.app_context():
        import_csv(resource_file({}), "resources")
        base = {
            "external_id": "first",
            "resource_external_id": "custom-room",
            "organizer": "Человек",
            "contact": "test@example.com",
            "date": booking_form["date"],
            "day_offset": "",
            "start": "10:00",
            "end": "11:00",
            "participants": "4",
            "purpose": "Тест",
            "status": "confirmed",
        }
        content = csv_bytes(
            list(base),
            [base, {**base, "external_id": "second", "start": "10:30", "end": "11:30"}],
        )
        with pytest.raises(ImportError) as error:
            import_csv(content, "bookings")
        assert "Строка 3" in error.value.errors[0]
        assert get_db().execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 0
        # Импортированная отменённая запись может пересекаться со встречей и не занимает комнату.
        content = csv_bytes(
            list(base), [base, {**base, "external_id": "second", "status": "cancelled"}]
        )
        assert import_csv(content, "bookings") == (2, 0)
        statuses = (
            get_db().execute("SELECT status FROM bookings ORDER BY id").fetchall()
        )
        assert [row["status"] for row in statuses] == ["confirmed", "cancelled"]


# Проверяет форму импорта, защиту CSRF и скачивание разрешённых примеров и шаблонов.
def test_import_web_ui_csrf_and_downloads(app):
    client = app.test_client()
    assert client.get("/import").status_code == 200
    with client.session_transaction() as session:
        token = session["csrf_token"]
    assert client.post("/import/demo").status_code == 400
    response = client.post(
        "/import/demo", data={"csrf_token": token}, follow_redirects=True
    )
    assert "Учебный набор загружен" in response.text
    response = client.post(
        "/import",
        data={
            "csrf_token": token,
            "kind": "resources",
            "file": (BytesIO(resource_file({})), "own.csv"),
        },
        follow_redirects=True,
    )
    assert "Добавлено 1" in response.text
    assert client.get("/import/files/resources-template.csv").status_code == 200
    assert client.get("/import/files/not-allowed.csv").status_code == 404


# Открывает старую схему и проверяет добавление ключей импорта с сохранением бронирований.
def test_old_database_migration_preserves_bookings(app, booking_form, tmp_path):
    with app.app_context():
        save_booking(booking_form)
        connection = get_db()
        connection.execute("DROP INDEX resources_import_key")
        connection.execute("DROP INDEX bookings_import_key")
        connection.execute("ALTER TABLE resources DROP COLUMN import_key")
        connection.execute("ALTER TABLE bookings DROP COLUMN import_key")
        connection.commit()
    reopened = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-only-key",
            "DATABASE": app.config["DATABASE"],
        }
    )
    with reopened.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1
        assert "import_key" in {
            row["name"] for row in get_db().execute("PRAGMA table_info(bookings)")
        }
