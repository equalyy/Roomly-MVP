# Офлайн-вход в приложение. Добавляет готовые библиотеки в пути импорта Python
# и передаёт управление серверу из start.py без установки пакетов.
# ROOMLY_RUNTIME_DIR задаётся корневыми START-файлами; отдельный ZIP использует свою папку runtime.

"""Start a release bundle using only its bundled Python and packages."""

import os
import site
import sys
from pathlib import Path

# Папка сайта и пользовательских данных остаётся общей; путь к библиотекам может указывать на кеш.
ROOT = Path(__file__).resolve().parent.parent
RUNTIME = Path(os.environ.get("ROOMLY_RUNTIME_DIR", ROOT / "runtime"))
PACKAGES = RUNTIME / "packages"
# Читаем служебные .pth пакетов, затем отдаём включённым библиотекам приоритет при импорте.
site.addsitedir(str(PACKAGES))
sys.path.insert(0, str(PACKAGES))
sys.path.insert(0, str(ROOT / "launcher"))

from start import serve  # noqa: E402

if __name__ == "__main__":
    serve()
