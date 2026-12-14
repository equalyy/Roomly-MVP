# HTTP-маршруты сайта: принимают запросы, обращаются к сервисам и возвращают
# HTML-шаблоны, JSON, фотографии или файлы выгрузки. Основные правила проверяются в services.py.
# Blueprint web подключается в create_app из __init__.py; названия web.* используются в url_for.

from datetime import date, datetime, timedelta
import hmac
from io import BytesIO
import secrets
import sqlite3
import time
from pathlib import Path
from threading import Timer

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from .db import get_db
from .services import (
    TIME_SLOTS,
    ValidationError,
    booking_state,
    cancel_booking,
    default_interval,
    now_moscow,
    parse_interval,
    save_booking,
    save_resource,
)

# Именованная группа web объединяет маршруты и используется в вызовах url_for из шаблонов.
bp = Blueprint("web", __name__)
# Общая SQL-основа присоединяет сведения комнаты к брони для журнала, календаря и карточки.
BOOKING_SELECT = "SELECT b.*, r.name AS resource_name, r.kind, r.capacity FROM bookings b JOIN resources r ON r.id=b.resource_id"


# GET /clock возвращает текущее серверное время для синхронизации часов в app.js.
@bp.get("/clock")
def clock():
    return {"now": now_moscow().isoformat()}


# Читает фотографию из SQLite по её ID и отдаёт байты с сохранённым MIME-типом.
@bp.get("/photos/<photo_id>")
def resource_photo(photo_id):
    photo = (
        get_db()
        .execute("SELECT data, mime_type FROM resource_photos WHERE id=?", (photo_id,))
        .fetchone()
    )
    if photo is None:
        abort(404, description="Фотография не найдена.")
    return send_file(BytesIO(photo["data"]), mimetype=photo["mime_type"])


# Считает сохранённые комнаты и брони для страницы выгрузки и полной очистки.
@bp.get("/data")
def data_management():
    db = get_db()
    room_count = db.execute("SELECT COUNT(*) FROM resources").fetchone()[0]
    booking_count = db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]
    return render_template(
        "data.html", page="data", room_count=room_count, booking_count=booking_count
    )


# Отдаёт общий ZIP как скачиваемый файл с московской датой и временем в имени.
@bp.get("/data/export")
def data_export():
    from .exports import create_export_archive

    return send_file(
        create_export_archive(),
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"roomly-data-{now_moscow():%Y-%m-%d-%H%M%S}.zip",
    )


# Создаёт в сессии одноразовый токен очистки и момент разрешения через три секунды.
# Браузер получает токен и длительность отсчёта, но сервер отдельно проверит ожидание.
@bp.post("/data/clear/prepare")
def clear_prepare():
    token = secrets.token_hex(32)
    session["clear_confirmation"] = {"token": token, "ready_at": time.time() + 3}
    return {"token": token, "delay_ms": 3000}


# Проверяет токен подтверждения и серверный таймер, затем очищает данные.
# После успеха токен удаляется, чтобы повторный запрос не использовал старое подтверждение.
@bp.post("/data/clear")
def data_clear():
    from .exports import clear_saved_data

    confirmation = session.get("clear_confirmation", {})
    token = request.form.get("confirmation_token", "")
    if not token or not hmac.compare_digest(
        confirmation.get("token", "").encode(), token.encode()
    ):
        abort(400, description="Откройте подтверждение очистки заново.")
    if time.time() < confirmation["ready_at"]:
        abort(
            400,
            description="Перед очисткой дождитесь окончания трёхсекундного таймера.",
        )
    clear_saved_data()
    session.pop("clear_confirmation", None)
    flash("Все бронирования и комнаты удалены. База готова к новым данным.", "success")
    return redirect(url_for("web.data_management"))


# Повторяет фильтры журнала и выгружает только выбранные бронирования в CSV.
@bp.get("/bookings/export")
def bookings_export():
    from .exports import BOOKING_COLUMNS, csv_content

    rows, errors = find_bookings(request.args.to_dict())
    if errors:
        abort(400, description="Исправьте фильтры журнала перед выгрузкой.")
    return send_file(
        BytesIO(csv_content(rows, BOOKING_COLUMNS)),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"roomly-bookings-{now_moscow():%Y-%m-%d-%H%M%S}.csv",
    )


# Служебный адрес возвращает ID локального экземпляра.
# Запускатель использует его, чтобы отличить свой сервер от чужого процесса на этом порту.
@bp.get("/launcher/health")
def launcher_health():
    if not current_app.config.get("MANAGED_LAUNCH"):
        abort(404)
    return {"instance": current_app.config["LAUNCH_INSTANCE"]}


# Планирует остановку локального сервера после отправки ответа браузеру.
# Доступен только при управляемом запуске через START-файл.
@bp.post("/launcher/stop")
def launcher_stop():
    callback = current_app.config.get("STOP_CALLBACK")
    if not callback:
        abort(404)
    Timer(0.5, callback).start()
    return "<!doctype html><html lang='ru'><meta charset='utf-8'><title>Roomly завершает работу</title><h1>Roomly завершает работу</h1><p>Данные сохранены. Это окно можно закрыть.</p></html>"


# Загружает комнаты и брони из двух учебных CSV в общей транзакции.
# Если второй файл содержит ошибку, изменения первого также отменяются.
@bp.post("/import/demo")
def import_demo():
    from .db import write_transaction
    from .imports import ImportError, import_csv

    folder = Path(
        current_app.config.get(
            "IMPORT_DATA_DIR", Path(current_app.root_path).parent / "data"
        )
    )
    try:
        with write_transaction():
            resources = import_csv((folder / "resources.csv").read_bytes(), "resources")
            bookings = import_csv((folder / "bookings.csv").read_bytes(), "bookings")
        flash(
            f"Учебный набор загружен. Добавлено комнат {resources[0]}, бронирований {bookings[0]}. Существующие записи сохранены.",
            "success",
        )
        return redirect(url_for("web.search"))
    except ImportError as error:
        return render_template(
            "import.html", page="import", errors=error.errors, kind="resources"
        ), 422


# Показывает форму либо принимает CSV до 2 МБ и выводит результат импорта.
# Чтение и проверка записей выполняются в imports.py.
@bp.route("/import", methods=["GET", "POST"])
def data_import():
    from .imports import ImportError, import_csv

    errors = []
    if (
        request.method == "POST"
        and request.content_length
        and request.content_length > 2 * 1024 * 1024
    ):
        abort(413, description="Размер CSV-запроса превышает 2 МБ.")
    kind = request.form.get("kind", "resources")
    if request.method == "POST":
        upload = request.files.get("file")
        if not upload or not upload.filename:
            errors = ["Выберите CSV-файл из папки data."]
        else:
            try:
                added, skipped = import_csv(upload.read(), kind)
                flash(
                    f"Импорт завершён. Добавлено {added}, уже существовали {skipped}.",
                    "success",
                )
                return redirect(url_for("web.data_import"))
            except ImportError as error:
                errors = error.errors
    return render_template(
        "import.html", page="import", errors=errors, kind=kind
    ), 422 if errors else 200


# Отдаёт только четыре заранее разрешённых файла примеров и шаблонов из data.
@bp.get("/import/files/<name>")
def import_file(name):
    names = {
        "resources.csv",
        "bookings.csv",
        "resources-template.csv",
        "bookings-template.csv",
    }
    if name not in names:
        abort(404)
    folder = Path(
        current_app.config.get(
            "IMPORT_DATA_DIR", Path(current_app.root_path).parent / "data"
        )
    )
    return send_file(
        folder / name,
        as_attachment=True,
        download_name=name,
        mimetype="text/csv; charset=utf-8",
    )


# Находит комнату по ID или завершает запрос понятной ошибкой 404.
def get_resource(resource_id):
    resource = (
        get_db()
        .execute("SELECT * FROM resources WHERE id=?", (resource_id,))
        .fetchone()
    )
    if resource is None:
        abort(404, description="Комната не найдена.")
    return resource


# Читает бронь вместе с названием и вместимостью комнаты; при отсутствии возвращает 404.
def get_booking(booking_id):
    booking = (
        get_db().execute(BOOKING_SELECT + " WHERE b.id=?", (booking_id,)).fetchone()
    )
    if booking is None:
        abort(404, description="Бронирование не найдено.")
    return booking


# Готовит для шаблонов слоты времени, функцию статуса и фотографии, сгруппированные по комнате.
@bp.app_context_processor
def template_helpers():
    photo_map = {}
    for photo in get_db().execute(
        "SELECT id, resource_id, slot FROM resource_photos ORDER BY slot"
    ):
        photo_map.setdefault(photo["resource_id"], []).append(photo)
    return {
        "booking_state": booking_state,
        "time_slots": TIME_SLOTS,
        "photo_map": photo_map,
    }


# Главная страница: проверяет фильтры, выбирает подходящие пространства и отмечает занятые.
# Дополнительно подготавливает статистику и ближайшие пять встреч выбранного дня.
@bp.get("/")
def search():
    form = request.args.to_dict() if request.args else default_interval()
    form.setdefault("kind", "all")
    form.setdefault("q", "")
    errors = {}
    resources = []
    available = set()
    db = get_db()
    try:
        day, start, end, participants = parse_interval(form)
        if form["kind"] not in ("all", "room", "desk"):
            raise ValidationError({"kind": "Выберите корректный тип."})
        query = "SELECT * FROM resources WHERE active=1 AND capacity>=?"
        values = [participants]
        if form["kind"] != "all":
            query += " AND kind=?"
            values.append(form["kind"])
        if form["q"].strip():
            query += " AND (name LIKE ? OR description LIKE ?)"
            values.extend([f"%{form['q'].strip()}%"] * 2)
        resources = db.execute(query + " ORDER BY kind DESC, id", values).fetchall()
        # Комната занята, если действующая бронь начинается до конца поиска и заканчивается после старта.
        occupied = {
            row["resource_id"]
            for row in db.execute(
                "SELECT resource_id FROM bookings WHERE status='confirmed' AND start_at<? AND end_at>?",
                (end, start),
            )
        }
        available = {r["id"] for r in resources if r["id"] not in occupied}
        if form.get("only_available") == "1":
            resources = [r for r in resources if r["id"] in available]
    except ValidationError as error:
        errors = error.errors
    selected_day = (
        form.get("date") if "date" not in errors else default_interval()["date"]
    )
    agenda = db.execute(
        BOOKING_SELECT
        + " WHERE b.local_date=? AND b.status='confirmed' ORDER BY b.start_at LIMIT 5",
        (selected_day,),
    ).fetchall()
    stats = db.execute(
        "SELECT COUNT(*) AS total, SUM(kind='room') AS rooms, SUM(kind='desk') AS desks FROM resources WHERE active=1"
    ).fetchone()
    return render_template(
        "search.html",
        page="search",
        form=form,
        errors=errors,
        resources=resources,
        available=available,
        agenda=agenda,
        stats=stats,
        selected_day=selected_day,
    )


# Показывает справочник всех комнат и мест, включая отключённые, с фильтром по типу.
@bp.get("/resources")
def resources():
    kind = request.args.get("kind", "all")
    query = "SELECT * FROM resources"
    values = []
    if kind in ("room", "desk"):
        query += " WHERE kind=?"
        values.append(kind)
    rows = (
        get_db()
        .execute(query + " ORDER BY active DESC, kind DESC, id", values)
        .fetchall()
    )
    return render_template(
        "resources.html", page="resources", resources=rows, kind=kind
    )


# Обрабатывает создание и редактирование комнаты, включая фотографии и интерьер.
# При ошибке возвращает введённые значения и актуальный предпросмотр вместо потери формы.
@bp.route("/resources/new", methods=["GET", "POST"])
@bp.route("/resources/<int:resource_id>/edit", methods=["GET", "POST"])
def resource_form(resource_id=None):
    from .visuals import VISUAL_DEFAULTS

    resource = get_resource(resource_id) if resource_id else None
    form = (
        request.form
        if request.method == "POST"
        else (
            dict(resource)
            if resource
            else {**VISUAL_DEFAULTS, "kind": "room", "capacity": "4", "active": "1"}
        )
    )
    errors = {}
    status = 200
    if request.method == "POST":
        try:
            save_resource(
                form,
                resource_id,
                photos=request.files.getlist("photos")
                if form.get("visual_mode") == "photos"
                else (),
                remove_photos=request.form.getlist("remove_photos"),
            )
            flash("Комната сохранена.", "success")
            return redirect(url_for("web.resources"))
        except ValidationError as error:
            errors, status = error.errors, error.status
    preview = {
        **VISUAL_DEFAULTS,
        **(dict(resource) if resource else {}),
        **dict(form),
        "id": resource_id or 0,
    }
    # Браузер не отправляет снятый checkbox, поэтому отсутствие has_plants означает ноль.
    if request.method == "POST" and form.get("visual_editor") == "1":
        preview["has_plants"] = int(form.get("has_plants") == "1")
    selected_removals = (
        request.form.getlist("remove_photos") if request.method == "POST" else []
    )
    return render_template(
        "resource_form.html",
        page="resources",
        form=form,
        errors=errors,
        resource=resource,
        preview=preview,
        selected_removals=selected_removals,
    ), status


# Удаляет комнату без истории. Внешний ключ SQLite защищает комнаты с бронированиями;
# в этом случае пользователю предлагается отключить комнату, сохранив историю.
@bp.post("/resources/<int:resource_id>/delete")
def resource_delete(resource_id):
    get_resource(resource_id)
    db = get_db()
    try:
        db.execute("DELETE FROM resources WHERE id=?", (resource_id,))
        db.commit()
        flash("Комната удалена.", "success")
    except sqlite3.IntegrityError:
        db.rollback()
        flash(
            "У комнаты есть бронирования. Отключите её в форме редактирования, чтобы сохранить историю.",
            "error",
        )
    return redirect(url_for("web.resources"))


# Общая форма создания и редактирования брони; может получить интервал из календаря.
# Запись выполняется через save_booking, ошибки возвращаются рядом с введёнными полями.
@bp.route("/bookings/new", methods=["GET", "POST"])
@bp.route("/bookings/<int:booking_id>/edit", methods=["GET", "POST"])
def booking_form(booking_id=None):
    booking = get_booking(booking_id) if booking_id else None
    if booking and booking_state(booking)[0] != "upcoming":
        flash("Изменить можно только предстоящее действующее бронирование.", "error")
        return redirect(url_for("web.booking_detail", booking_id=booking_id))
    form = {**default_interval(), **request.args.to_dict()}
    if booking:
        form = {
            **dict(booking),
            "date": booking["local_date"],
            "start": datetime.fromisoformat(booking["start_at"]).strftime("%H:%M"),
            "end": datetime.fromisoformat(booking["end_at"]).strftime("%H:%M"),
        }
    if request.method == "POST":
        form = request.form
    errors = {}
    status = 200
    if request.method == "POST":
        try:
            saved_id = save_booking(form, booking_id)
            flash(
                "Изменения сохранены." if booking else "Бронирование подтверждено.",
                "success",
            )
            return redirect(url_for("web.booking_detail", booking_id=saved_id))
        except ValidationError as error:
            errors, status = error.errors, error.status
    rows = (
        get_db()
        .execute("SELECT * FROM resources WHERE active=1 ORDER BY kind DESC, id")
        .fetchall()
    )
    return render_template(
        "booking_form.html",
        page="bookings",
        form=form,
        errors=errors,
        booking=booking,
        resources=rows,
    ), status


# Показывает сведения одной брони и её вычисленное текущее состояние.
@bp.get("/bookings/<int:booking_id>")
def booking_detail(booking_id):
    booking = get_booking(booking_id)
    return render_template(
        "booking_detail.html",
        page="bookings",
        booking=booking,
        state=booking_state(booking),
    )


# Принимает защищённую POST-форму отмены, сообщает результат и возвращает к карточке.
@bp.post("/bookings/<int:booking_id>/cancel")
def booking_cancel(booking_id):
    get_booking(booking_id)
    try:
        cancel_booking(booking_id)
        flash("Бронирование отменено. Интервал снова доступен.", "success")
    except ValidationError as error:
        flash(next(iter(error.errors.values())), "error")
    return redirect(url_for("web.booking_detail", booking_id=booking_id))


# Собирает параметризованный SQL по датам, комнате, состоянию и поисковой строке.
# Одна функция обслуживает журнал и CSV-выгрузку, поэтому их фильтры совпадают.
def find_bookings(form):
    errors = {}
    clauses, values = [], []
    for field, operator in [("from_date", ">="), ("to_date", "<=")]:
        if form.get(field):
            try:
                parsed = date.fromisoformat(form[field])
                if parsed.isoformat() != form[field]:
                    raise ValueError
                clauses.append(f"b.local_date{operator}?")
                values.append(form[field])
            except ValueError:
                errors[field] = "Укажите корректную дату."
    if (
        form.get("from_date")
        and form.get("to_date")
        and form["from_date"] > form["to_date"]
    ):
        errors["to_date"] = "Конец периода должен быть не раньше начала."
    if form.get("resource_id"):
        clauses.append("b.resource_id=?")
        values.append(form["resource_id"])
    states = {
        "upcoming": (
            "b.status='confirmed' AND b.start_at>?",
            [now_moscow().isoformat()],
        ),
        "ongoing": (
            "b.status='confirmed' AND b.start_at<=? AND b.end_at>?",
            [now_moscow().isoformat()] * 2,
        ),
        "finished": (
            "b.status='confirmed' AND b.end_at<=?",
            [now_moscow().isoformat()],
        ),
        "cancelled": ("b.status='cancelled'", []),
    }
    if form.get("status") in states:
        clause, arguments = states[form["status"]]
        clauses.append(clause)
        values.extend(arguments)
    if form.get("q", "").strip():
        clauses.append("(b.organizer LIKE ? OR b.purpose LIKE ? OR b.contact LIKE ?)")
        values.extend([f"%{form['q'].strip()}%"] * 3)
    query = BOOKING_SELECT + (" WHERE " + " AND ".join(clauses) if clauses else "")
    rows = (
        get_db()
        .execute(query + " ORDER BY b.start_at DESC, b.id DESC", values)
        .fetchall()
        if not errors
        else []
    )
    return rows, errors


# Передаёт отфильтрованные записи, комнаты и ошибки формы шаблону журнала.
@bp.get("/bookings")
def bookings():
    form = request.args.to_dict()
    rows, errors = find_bookings(form)
    resources = get_db().execute("SELECT * FROM resources ORDER BY name").fetchall()
    return render_template(
        "bookings.html",
        page="bookings",
        bookings=rows,
        resources=resources,
        form=form,
        errors=errors,
    )


# Строит дневную сетку из 24 получасовых ячеек на каждую комнату.
# Занятая встречей область объединяется через span, свободные ячейки ведут к созданию брони.
@bp.get("/calendar")
def calendar():
    raw_date = request.args.get("date", now_moscow().date().isoformat())
    errors = {}
    try:
        day = date.fromisoformat(raw_date)
        if day.isoformat() != raw_date:
            raise ValueError
    except ValueError:
        errors["date"] = "Выберите корректную дату в формате ГГГГ-ММ-ДД."
        day = now_moscow().date()
    resources = (
        get_db().execute("SELECT * FROM resources ORDER BY kind DESC, id").fetchall()
    )
    bookings = (
        get_db()
        .execute(
            BOOKING_SELECT
            + " WHERE b.local_date=? AND b.status='confirmed' ORDER BY b.start_at",
            (day.isoformat(),),
        )
        .fetchall()
    )
    grid = []
    for resource in resources:
        resource_bookings = [b for b in bookings if b["resource_id"] == resource["id"]]
        cells = []
        index = 0
        # Вместо отдельных клеток под встречей создаём одну с шириной в нужное число получасов.
        while index < 24:
            slot = TIME_SLOTS[index]
            booking = next(
                (b for b in resource_bookings if b["start_at"][11:16] == slot), None
            )
            if booking:
                end_index = TIME_SLOTS.index(booking["end_at"][11:16])
                span = end_index - index
                cells.append({"booking": booking, "span": span, "time": slot})
                index = end_index
            else:
                cells.append(
                    {
                        "booking": None,
                        "span": 1,
                        "time": slot,
                        "end": TIME_SLOTS[index + 1],
                    }
                )
                index += 1
        grid.append((resource, cells))
    return render_template(
        "calendar.html",
        page="calendar",
        day=day,
        grid=grid,
        errors=errors,
        booking_count=len(bookings),
        previous=day - timedelta(days=1) if day > date.min else None,
        following=day + timedelta(days=1) if day < date.max else None,
    )
