# Точка сборки Flask-приложения. Здесь соединяются настройки, база данных,
# маршруты из views.py, защита форм и общие данные HTML-шаблонов.
# Логика бронирования вынесена в services.py, оформление страниц — в templates и static.

import hmac
import os
import secrets
from pathlib import Path

import click
from flask import Flask, abort, request, session

from .db import close_db, init_db
from .services import MOSCOW, now_moscow


# Фабрика приложения: читает конфигурацию, дополняет схему БД и подключает обработчики.
# Аргумент test_config позволяет тестам подменить путь к базе и секретный ключ.
def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY"),
        DATABASE=os.environ.get(
            "DATABASE", str(Path(app.instance_path) / "mesto.sqlite3")
        ),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=16 * 1024 * 1024,
    )
    if test_config:
        app.config.update(test_config)
    if not app.config["SECRET_KEY"]:
        raise RuntimeError(
            "Задайте SECRET_KEY в окружении или в локальном .env. См. README.md."
        )

    app.teardown_appcontext(close_db)
    with app.app_context():
        init_db()

    # Перед каждым запросом создаёт токен сессии, а для POST сверяет его с полем формы.
    # Чужая или устаревшая форма получает ошибку 400 до выполнения изменения данных.
    @app.before_request
    def check_csrf():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_hex(32)
        if request.method == "POST":
            submitted = request.form.get("csrf_token", "")
            if not hmac.compare_digest(session["csrf_token"], submitted):
                abort(
                    400,
                    description="Срок действия формы истёк. Обновите страницу и повторите действие.",
                )

    # Добавляет защитные HTTP-заголовки и разрешает скрипты и стили только с этого сайта.
    # Динамические ответы не кешируются, чтобы интерфейс показывал актуальные данные.
    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; script-src 'self'; "
            "img-src 'self' data: blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        )
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    # Передаёт во все шаблоны московскую дату, текущее время и токен формы.
    @app.context_processor
    def shared_context():
        now = now_moscow()
        return {
            "now": now,
            "today": now.date().isoformat(),
            "csrf_token": session.get("csrf_token", ""),
        }

    # Шаблонный фильтр clock: переводит ISO-дату в московское время вида ЧЧ:ММ.
    @app.template_filter("clock")
    def clock(value):
        from datetime import datetime

        return datetime.fromisoformat(value).astimezone(MOSCOW).strftime("%H:%M")

    # Шаблонный фильтр ru_date: превращает дату в русскую подпись, например «28 ноября».
    @app.template_filter("ru_date")
    def ru_date(value):
        from datetime import date

        months = [
            "января",
            "февраля",
            "марта",
            "апреля",
            "мая",
            "июня",
            "июля",
            "августа",
            "сентября",
            "октября",
            "ноября",
            "декабря",
        ]
        day = date.fromisoformat(str(value)[:10])
        return f"{day.day} {months[day.month - 1]}"

    # Команда flask init-db создаёт недостающие таблицы и столбцы без удаления записей.
    @app.cli.command("init-db")
    def init_command():
        init_db()
        click.echo("Схема БД готова. Существующие данные сохранены.")

    # Команда flask seed-demo добавляет учебные записи и сообщает число новых объектов.
    @app.cli.command("seed-demo")
    def seed_command():
        from .demo import seed_demo

        result = seed_demo()
        click.echo(
            f"Учебные примеры добавлены: {result[0]} комнат, {result[1]} бронирований. Повторный запуск сохраняет данные."
        )

    from .views import bp

    app.register_blueprint(bp)

    # Общий экран ошибок 400, 404 и 413. Для слишком большого запроса
    # пояснение зависит от того, отправлял пользователь фотографии или другой файл.
    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def error_page(error):
        from flask import render_template

        if error.code == 413:
            if request.endpoint == "web.resource_form":
                error.description = "Размер запроса превышает 16 МБ. Загрузите до 3 фотографий размером до 5 МБ каждая."
            else:
                error.description = (
                    "Размер запроса превышает 2 МБ. Выберите файл меньшего размера."
                )
        return render_template("error.html", error=error, page=""), error.code

    return app
