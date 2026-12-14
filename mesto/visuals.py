# Сохранение обложек комнат: настройки CSS-интерьера и до трёх фотографий.
# Pillow проверяет и нормализует изображения; готовые JPEG хранятся в SQLite вместе с комнатой.

from io import BytesIO
import uuid
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

from .services import ValidationError

# Размер ограничивается до декодирования; разрешение дополнительно проверяется внутри prepare_photos.
MAX_PHOTO_BYTES = 5 * 1024 * 1024
# Эти значения согласованы с полями формы, CSS-классами и миграцией в db.init_db.
VISUAL_DEFAULTS = {
    "visual_mode": "interior",
    "interior_theme": "auto",
    "table_size": "large",
    "table_shape": "rounded",
    "board_kind": "whiteboard",
    "has_plants": 1,
}
VISUAL_CHOICES = {
    "visual_mode": {"interior", "photos"},
    "interior_theme": {"auto", "sand", "sage", "stone", "graphite"},
    "table_size": {"large", "small"},
    "table_shape": {"rounded", "rectangular", "round"},
    "board_kind": {"none", "whiteboard", "screen"},
}


# Проверяет число, размер и формат снимков, применяет EXIF-поворот и уменьшает изображение.
# Возвращает JPEG в памяти без исходных метаданных; запись в базу выполняется позже.
def prepare_photos(uploads):
    files = [upload for upload in uploads if upload.filename]
    if len(files) > 3:
        raise ValidationError({"photos": "Можно сохранить до 3 фотографий комнаты."})
    prepared = []
    for upload in files:
        raw = upload.read(MAX_PHOTO_BYTES + 1)
        if len(raw) > MAX_PHOTO_BYTES:
            raise ValidationError({"photos": "Размер одной фотографии — до 5 МБ."})
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(BytesIO(raw)) as original:
                    if original.format not in {"JPEG", "PNG", "WEBP"}:
                        raise ValueError
                    if original.width * original.height > 25_000_000:
                        raise ValidationError(
                            {"photos": "Разрешение фотографии — до 25 мегапикселей."}
                        )
                    # Учитываем поворот камеры телефона до уменьшения размеров фотографии.
                    image = ImageOps.exif_transpose(original)
                    image.thumbnail((1600, 1200))
                    if image.mode in {"RGBA", "LA", "P"}:
                        rgba = image.convert("RGBA")
                        image = Image.new("RGB", rgba.size, "white")
                        image.paste(rgba, mask=rgba.getchannel("A"))
                    else:
                        image = image.convert("RGB")
                    # Повторная запись в JPEG удаляет исходные метаданные и сохраняет единый формат.
                    stream = BytesIO()
                    image.save(stream, format="JPEG", quality=85, optimize=True)
                    prepared.append(stream.getvalue())
        except (
            UnidentifiedImageError,
            OSError,
            ValueError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
        ):
            raise ValidationError(
                {
                    "photos": "Загрузите исправные фотографии в формате JPEG, PNG или WebP."
                }
            ) from None
    return prepared


# Проверяет варианты интерьера, принадлежность удаляемых снимков и общий лимит трёх фото.
# Записывает оформление, удаляет выбранные фото и добавляет новые через уже открытую транзакцию.
def save_visuals(db, resource_id, form, original, new_photos, remove_photos):
    values = {**VISUAL_DEFAULTS, **(dict(original) if original else {})}
    errors = {}
    for key, choices in VISUAL_CHOICES.items():
        values[key] = form.get(key, values[key])
        if values[key] not in choices:
            errors[key] = "Выберите один из предложенных вариантов оформления."
    if form.get("visual_editor") == "1":
        values["has_plants"] = int(form.get("has_plants") == "1")
    existing = db.execute(
        "SELECT id, slot FROM resource_photos WHERE resource_id=? ORDER BY slot",
        (resource_id,),
    ).fetchall()
    existing_ids = {photo["id"] for photo in existing}
    removed = set(remove_photos)
    if not removed <= existing_ids:
        errors["photos"] = (
            "Фотография уже удалена или принадлежит другой комнате. Обновите форму."
        )
    retained = [photo for photo in existing if photo["id"] not in removed]
    photo_count = len(retained) + len(new_photos)
    if photo_count > 3:
        errors["photos"] = (
            "Можно сохранить до 3 фотографий. Удалите лишние перед добавлением новых."
        )
    if values["visual_mode"] == "photos" and photo_count == 0:
        errors["photos"] = (
            "Добавьте хотя бы одну фотографию или выберите готовый интерьер."
        )
    if errors:
        raise ValidationError(errors)
    db.execute(
        "UPDATE resources SET visual_mode=?, interior_theme=?, table_size=?, table_shape=?, board_kind=?, has_plants=? WHERE id=?",
        (
            values["visual_mode"],
            values["interior_theme"],
            values["table_size"],
            values["table_shape"],
            values["board_kind"],
            values["has_plants"],
            resource_id,
        ),
    )
    for photo_id in removed:
        db.execute(
            "DELETE FROM resource_photos WHERE id=? AND resource_id=?",
            (photo_id, resource_id),
        )
    # Сначала уплотняем позиции оставшихся снимков, затем добавляем новые.
    # Каждое перемещение занимает свободную позицию, сохраняя ID и порядок фотографий.
    for slot, photo in enumerate(retained):
        db.execute("UPDATE resource_photos SET slot=? WHERE id=?", (slot, photo["id"]))
    free_slots = list(range(len(retained), 3))
    for slot, data in zip(free_slots, new_photos):
        db.execute(
            "INSERT INTO resource_photos (id, resource_id, slot, mime_type, data) VALUES (?, ?, ?, ?, ?)",
            (uuid.uuid4().hex, resource_id, slot, "image/jpeg", data),
        )
