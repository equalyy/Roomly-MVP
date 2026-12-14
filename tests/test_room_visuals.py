# Проверки оформления комнат: фотографии, ограничения файлов, EXIF-поворот,
# сохранение интерьера, выдача изображений, экспорт и совместимость со старой базой.

from datetime import datetime, timedelta
from io import BytesIO
import json
import re
from zipfile import ZipFile

from PIL import Image
import pytest
from werkzeug.datastructures import FileStorage

from mesto import create_app
from mesto.db import get_db
from mesto.exports import clear_saved_data
from mesto.services import ValidationError, save_resource
from mesto.visuals import MAX_PHOTO_BYTES, VISUAL_DEFAULTS


# Генерирует тестовую картинку в памяти без внешних файлов и настоящих пользовательских снимков.
def photo(color="gold", size=(800, 600), file_format="PNG"):
    stream = BytesIO()
    Image.new("RGB", size, color).save(stream, format=file_format)
    stream.seek(0)
    return FileStorage(stream, filename="room.png", content_type="image/png")


# Возвращает корректную форму комнаты с возможностью заменить отдельные поля.
def room_form(**changes):
    return {
        "name": "Комната с обложкой",
        "kind": "room",
        "capacity": "4",
        "description": "Описание комнаты",
        "active": "1",
        **changes,
    }


# Проверяет сохранение трёх снимков, перевод в JPEG и уменьшение размеров.
def test_three_photos_are_saved_and_normalized(app):
    with app.app_context():
        room_id = save_resource(
            room_form(visual_mode="photos"),
            photos=[
                photo("red", file_format="JPEG"),
                photo("green", file_format="WEBP"),
                photo("blue", (2000, 1500)),
            ],
        )
        rows = (
            get_db()
            .execute(
                "SELECT * FROM resource_photos WHERE resource_id=? ORDER BY slot",
                (room_id,),
            )
            .fetchall()
        )
        assert len(rows) == 3
        assert [row["slot"] for row in rows] == [0, 1, 2]
        assert len({row["id"] for row in rows}) == 3
        for row in rows:
            with Image.open(BytesIO(row["data"])) as image:
                assert image.format == "JPEG"
                assert image.width <= 1600 and image.height <= 1200
                assert row["mime_type"] == "image/jpeg"


# Неудачная замена фотографий не должна повреждать комнату и её прежние снимки.
def test_photo_limit_and_failed_edit_preserve_original_data(app):
    with app.app_context():
        room_id = save_resource(
            room_form(visual_mode="photos"), photos=[photo(), photo(), photo()]
        )
        original = (
            get_db()
            .execute(
                "SELECT id FROM resource_photos WHERE resource_id=? ORDER BY slot",
                (room_id,),
            )
            .fetchall()
        )
        with pytest.raises(ValidationError) as failure:
            save_resource(
                room_form(name="Не сохранять", visual_mode="photos"),
                room_id,
                photos=[photo()],
            )
        assert "photos" in failure.value.errors
        assert (
            get_db()
            .execute("SELECT name FROM resources WHERE id=?", (room_id,))
            .fetchone()[0]
            == "Комната с обложкой"
        )
        assert [row["id"] for row in original] == [
            row["id"]
            for row in get_db().execute(
                "SELECT id FROM resource_photos WHERE resource_id=? ORDER BY slot",
                (room_id,),
            )
        ]
        save_resource(
            room_form(visual_mode="photos"),
            room_id,
            photos=[photo("purple")],
            remove_photos=[original[0]["id"]],
        )
        updated = (
            get_db()
            .execute(
                "SELECT id FROM resource_photos WHERE resource_id=? ORDER BY slot",
                (room_id,),
            )
            .fetchall()
        )
        assert len(updated) == 3
        assert original[0]["id"] not in {row["id"] for row in updated}
        assert original[1]["id"] in {row["id"] for row in updated}


# Повреждённые или неподдерживаемые изображения отклоняются без изменения комнаты.
@pytest.mark.parametrize(
    "content",
    [b"<svg><script>bad()</script></svg>", b"not an image", b"\xff\xd8truncated"],
)
def test_invalid_upload_preserves_room(app, content):
    with app.app_context():
        with pytest.raises(ValidationError) as failure:
            save_resource(
                room_form(visual_mode="photos"),
                1,
                photos=[FileStorage(BytesIO(content), filename="photo.jpg")],
            )
        assert "photos" in failure.value.errors
        assert (
            get_db().execute("SELECT name FROM resources WHERE id=1").fetchone()[0]
            == "Тестовая комната"
        )
        assert (
            get_db().execute("SELECT COUNT(*) FROM resource_photos").fetchone()[0] == 0
        )


# Проверяет ограничения по размеру отдельного файла и количеству загруженных снимков.
def test_oversized_photo_and_four_files_rejected(app):
    with app.app_context():
        oversized = FileStorage(
            BytesIO(b"x" * (MAX_PHOTO_BYTES + 1)), filename="large.jpg"
        )
        with pytest.raises(ValidationError):
            save_resource(room_form(visual_mode="photos"), photos=[oversized])
        with pytest.raises(ValidationError):
            save_resource(
                room_form(visual_mode="photos"), photos=[photo() for _ in range(4)]
            )
        assert get_db().execute("SELECT COUNT(*) FROM resources").fetchone()[0] == 2


# Режим фотографий требует хотя бы один снимок; удалять фото другой комнаты нельзя.
def test_photo_mode_requires_photo_and_rejects_foreign_removal(app):
    with app.app_context():
        with pytest.raises(ValidationError):
            save_resource(room_form(visual_mode="photos"))
        other_id = save_resource(room_form(visual_mode="photos"), photos=[photo()])
        photo_id = (
            get_db()
            .execute("SELECT id FROM resource_photos WHERE resource_id=?", (other_id,))
            .fetchone()[0]
        )
        with pytest.raises(ValidationError):
            save_resource(room_form(), 1, remove_photos=[photo_id])
        assert (
            get_db().execute("SELECT COUNT(*) FROM resource_photos").fetchone()[0] == 1
        )
        with pytest.raises(ValidationError):
            save_resource(
                room_form(visual_mode="photos"), other_id, remove_photos=[photo_id]
            )
        save_resource(
            room_form(visual_mode="interior"), other_id, remove_photos=[photo_id]
        )
        assert (
            get_db().execute("SELECT COUNT(*) FROM resource_photos").fetchone()[0] == 0
        )


# Проверяет сохранение параметров интерьера и их совместимость со старым форматом формы.
def test_interior_settings_and_legacy_edit_are_persistent(app):
    form = room_form(
        visual_editor="1",
        visual_mode="interior",
        interior_theme="graphite",
        table_size="small",
        table_shape="round",
        board_kind="screen",
    )
    with app.app_context():
        room_id = save_resource(form)
        row = (
            get_db()
            .execute("SELECT * FROM resources WHERE id=?", (room_id,))
            .fetchone()
        )
        assert row["has_plants"] == 0
        assert row["interior_theme"] == "graphite"
        assert row["table_shape"] == "round"
        assert row["table_size"] == "small"
        assert row["board_kind"] == "screen"
        # Старый формат формы без новых полей должен сохранять настройки оформления.
        save_resource(room_form(name="Новое название"), room_id)
        row = (
            get_db()
            .execute("SELECT * FROM resources WHERE id=?", (room_id,))
            .fetchone()
        )
        assert row["interior_theme"] == "graphite" and row["has_plants"] == 0
        with pytest.raises(ValidationError):
            save_resource(room_form(interior_theme="unsupported"), room_id)
    response = app.test_client().get("/resources")
    for label in [
        "interior-graphite",
        "table-small",
        "shape-round",
        "board-screen",
        "without-plants",
    ]:
        assert label in response.text


# Проверяет выдачу фото по HTTP, наличие в экспорте, сохранение после перезапуска и полную очистку.
def test_photo_delivery_export_restart_and_clear(app):
    with app.app_context():
        room_id = save_resource(room_form(visual_mode="photos"), photos=[photo()])
        photo_id = (
            get_db()
            .execute("SELECT id FROM resource_photos WHERE resource_id=?", (room_id,))
            .fetchone()[0]
        )
    reopened = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-only-key",
            "DATABASE": app.config["DATABASE"],
        }
    )
    client = reopened.test_client()
    response = client.get("/photos/" + photo_id)
    assert response.status_code == 200 and response.mimetype == "image/jpeg"
    assert "no-store" in response.headers["Cache-Control"]
    with ZipFile(BytesIO(client.get("/data/export").data)) as archive:
        payload = json.loads(archive.read("data.json"))
        assert payload["format_version"] == 2
        metadata = payload["photos"][0]
        assert metadata["resource_id"] == room_id
        assert archive.read(metadata["file"]) == response.data
        assert payload["rooms"][-1]["visual_mode"] == "photos"
    with reopened.app_context():
        clear_saved_data()
        assert (
            get_db().execute("SELECT COUNT(*) FROM resource_photos").fetchone()[0] == 0
        )
    assert client.get("/photos/" + photo_id).status_code == 404


# Удаление комнаты должно каскадно удалять её снимки.
def test_resource_delete_removes_photos(app):
    with app.app_context():
        room_id = save_resource(room_form(visual_mode="photos"), photos=[photo()])
    client = app.test_client()
    client.get("/resources")
    with client.session_transaction() as session:
        token = session["csrf_token"]
    client.post(f"/resources/{room_id}/delete", data={"csrf_token": token})
    with app.app_context():
        assert (
            get_db().execute("SELECT COUNT(*) FROM resource_photos").fetchone()[0] == 0
        )


# Проверяет применение EXIF-ориентации телефонного снимка при нормализации.
def test_phone_orientation_is_applied(app):
    stream = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (60, 40), "gold").save(stream, format="JPEG", exif=exif)
    stream.seek(0)
    with app.app_context():
        room_id = save_resource(
            room_form(visual_mode="photos"),
            photos=[FileStorage(stream, filename="phone.jpg")],
        )
        data = (
            get_db()
            .execute("SELECT data FROM resource_photos WHERE resource_id=?", (room_id,))
            .fetchone()[0]
        )
        with Image.open(BytesIO(data)) as result:
            assert result.size == (40, 60)
            assert not result.getexif()


# Проверяет загрузку через multipart-форму и отображение ошибок файлов.
def test_web_form_upload_and_validation(app):
    client = app.test_client()
    client.get("/resources/new")
    with client.session_transaction() as session:
        token = session["csrf_token"]
    image = photo()
    response = client.post(
        "/resources/new",
        data={
            **room_form(visual_mode="photos"),
            "csrf_token": token,
            "photos": (image.stream, image.filename),
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "photo-gallery" in response.text
    response = client.post(
        "/resources/new", data={**room_form(visual_mode="photos"), "csrf_token": token}
    )
    assert response.status_code == 422
    assert "Добавьте хотя бы одну фотографию" in response.text


# Проверяет добавление настроек интерьера и таблицы снимков в существующую базу.
def test_old_database_visual_migration(app):
    with app.app_context():
        db = get_db()
        for name in VISUAL_DEFAULTS:
            db.execute(f"ALTER TABLE resources DROP COLUMN {name}")
        db.commit()
    reopened = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-only-key",
            "DATABASE": app.config["DATABASE"],
        }
    )
    with reopened.app_context():
        row = get_db().execute("SELECT * FROM resources WHERE id=1").fetchone()
        assert row["name"] == "Тестовая комната"
        assert {key: row[key] for key in VISUAL_DEFAULTS} == VISUAL_DEFAULTS


# Проверяет название Roomly, логотип R и элементы московских часов в HTML.
def test_roomly_brand_and_moscow_clock(app):
    client = app.test_client()
    html = client.get("/").text
    assert '<span class="brand-symbol">R</span>' in html
    assert "<span>R</span>" in html
    assert "Roomly — главная" in html
    assert ">м.</span>" not in html
    assert re.search(r'id="moscow-clock"[^>]+>\d{2}:\d{2}</time>', html)
    response = client.get("/clock")
    moment = datetime.fromisoformat(response.json["now"])
    assert moment.utcoffset() == timedelta(hours=3)
    assert "no-store" in response.headers["Cache-Control"]
