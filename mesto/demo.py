# Учебный набор вымышленных комнат, рабочих мест и встреч.
# Вызывается командой Flask seed-demo; повторный вызов сохраняет существующие записи и правки.

from datetime import datetime, time, timedelta

from .db import get_db
from .services import MOSCOW, now_moscow


# Создаёт 3 переговорные, 5 рабочих мест и до 15 встреч на ближайшие три дня.
# Уникальные demo_key предотвращают дубли, а проверка пересечений сохраняет реальные брони.
def seed_demo():
    """Add fictional examples once, preserving all edited and existing records."""
    db = get_db()
    resources = [
        (
            "room-orbit",
            "Орбита",
            "room",
            8,
            "Просторная переговорная для команды. Большой стол, экран и маркерная доска. Учебный пример.",
        ),
        (
            "room-focus",
            "Фокус",
            "room",
            4,
            "Тихая комната для небольших встреч. Круглый стол и доска для идей. Учебный пример.",
        ),
        (
            "room-horizon",
            "Горизонт",
            "room",
            12,
            "Комната для презентаций и командных сессий. Проектор и большой стол. Учебный пример.",
        ),
        *[
            (
                f"desk-{number}",
                f"Место {number:02d}",
                "desk",
                1,
                "Индивидуальное рабочее место в общей зоне. Стол, кресло и розетка. Учебный пример.",
            )
            for number in range(1, 6)
        ],
    ]
    created_resources = created_bookings = 0
    try:
        db.execute("BEGIN IMMEDIATE")
        for key, name, kind, capacity, description in resources:
            cursor = db.execute(
                "INSERT OR IGNORE INTO resources (demo_key, name, kind, capacity, description) VALUES (?, ?, ?, ?, ?)",
                (key, name, kind, capacity, description),
            )
            created_resources += cursor.rowcount
        people = [
            "Анна Лесная",
            "Михаил Соколов",
            "Дарья Мирная",
            "Илья Светлов",
            "Елена Озерова",
        ]
        purposes = [
            "Планирование недели",
            "Обсуждение проекта",
            "Командная встреча",
            "Работа над макетом",
            "Фокус на задачах",
        ]
        resource_keys = ["room-orbit", "room-focus", "room-horizon", "desk-1", "desk-3"]
        for offset in range(3):
            day = now_moscow().date() + timedelta(days=offset + 1)
            for index in range(5):
                demo_key = f"demo-booking-{offset}-{index}"
                if db.execute(
                    "SELECT 1 FROM bookings WHERE demo_key=?", (demo_key,)
                ).fetchone():
                    continue
                resource = db.execute(
                    "SELECT * FROM resources WHERE demo_key=?", (resource_keys[index],)
                ).fetchone()
                if resource is None or not resource["active"]:
                    continue
                start = datetime.combine(day, time(10 + index), MOSCOW)
                end = start + timedelta(hours=1)
                conflict = db.execute(
                    "SELECT 1 FROM bookings WHERE resource_id=? AND status='confirmed' AND start_at<? AND end_at>?",
                    (resource["id"], end.isoformat(), start.isoformat()),
                ).fetchone()
                if conflict:
                    continue
                count = min(resource["capacity"], [6, 4, 8, 1, 1][index])
                db.execute(
                    "INSERT INTO bookings (demo_key, resource_id, organizer, contact, local_date, start_at, end_at, participants, purpose, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        demo_key,
                        resource["id"],
                        people[index] + " (учебные данные)",
                        f"person{index + 1}@example.com",
                        day.isoformat(),
                        start.isoformat(),
                        end.isoformat(),
                        count,
                        purposes[index] + " · учебный пример",
                        now_moscow().isoformat(),
                    ),
                )
                created_bookings += 1
        db.commit()
    except Exception:
        db.rollback()
        raise
    return created_resources, created_bookings
