# Общие фикстуры pytest: временная база с двумя пространствами и корректная форма брони.
# Тесты получают их по имени аргумента; пользовательская база из instance не используется.

from datetime import timedelta

import pytest

from mesto import create_app
from mesto.services import now_moscow, save_resource


# Создаёт Flask с отдельной временной SQLite-базой и добавляет комнату на 4 человека
# и рабочее место на одного. Каждый тест получает независимые записи.
@pytest.fixture
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-only-key",
            "DATABASE": str(tmp_path / "test.sqlite3"),
        }
    )
    with app.app_context():
        save_resource(
            {
                "name": "Тестовая комната",
                "kind": "room",
                "capacity": "4",
                "description": "Учебная комната",
                "active": "1",
            }
        )
        save_resource(
            {
                "name": "Тестовое место",
                "kind": "desk",
                "capacity": "1",
                "description": "Учебное место",
                "active": "1",
            }
        )
    return app


# Возвращает корректные данные будущей встречи, которые тесты меняют для проверки ошибок.
@pytest.fixture
def booking_form():
    return {
        "resource_id": "1",
        "organizer": "Тестовый инициатор",
        "contact": "test@example.com",
        "date": (now_moscow().date() + timedelta(days=7)).isoformat(),
        "start": "10:00",
        "end": "11:00",
        "participants": "4",
        "purpose": "Учебная встреча",
    }
