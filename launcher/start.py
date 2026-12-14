# Управление локальным сервером Roomly: ключ сессии, блокировка повторного запуска,
# свободный порт, открытие браузера и корректная остановка с сохранением данных.
# Офлайн-запускатель portable.py вызывает serve напрямую; main умеет отдельно готовить venv.

"""Prepare the local environment and open Roomly without interactive commands."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import subprocess
import sys
from threading import Timer
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener
import venv
import webbrowser

ROOT = Path(__file__).resolve().parent.parent
INSTANCE = ROOT / "instance"
STATE_FILE = INSTANCE / "launcher.json"


# Межпроцессная блокировка файла .runtime/setup.lock для Windows и Unix.
# Не даёт двум одновременным открытиям создать два сервера для одной папки данных.
@contextmanager
def startup_lock():
    lock_path = ROOT / ".runtime" / "setup.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        deadline = time.monotonic() + 300
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise RuntimeError(
                        "Другой запуск ещё готовит приложение. Повторите позже."
                    ) from None
                time.sleep(0.2)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


# Дополнительный режим подготовки venv для запуска start.py напрямую.
# Сверяет путь и requirements.txt с маркером; готовые START-сборки обходят этот шаг через serve.
def prepare_environment():
    target = f"venv-{sys.platform}-{platform.machine().lower()}"
    environment_dir = ROOT / ".runtime" / target
    python = environment_dir / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    marker = environment_dir / "requirements.sha256"
    fingerprint = hashlib.sha256(
        (str(ROOT) + str(sys.executable)).encode()
        + (ROOT / "requirements.txt").read_bytes()
    ).hexdigest()
    if not python.exists() or not marker.exists() or marker.read_text() != fingerprint:
        print(
            "Устанавливаем компоненты. Первый запуск может занять несколько минут.",
            flush=True,
        )
        venv.EnvBuilder(with_pip=True, symlinks=False).create(environment_dir)
        environment = os.environ.copy()
        environment.update(
            PIP_NO_INPUT="1",
            PIP_DISABLE_PIP_VERSION_CHECK="1",
            PIP_CACHE_DIR=str(ROOT / ".runtime" / "pip-cache"),
        )
        subprocess.run(
            [str(python), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")],
            cwd=ROOT,
            env=environment,
            check=True,
        )
        marker.write_text(fingerprint)
    return python


# Проверяет сохранённый порт через /launcher/health и сравнивает ID экземпляра.
# Возвращает адрес только действительно работающего сервера этой папки приложения.
def existing_url():
    try:
        state = json.loads(STATE_FILE.read_text())
        port = int(state["port"])
        if not 1 <= port <= 65535:
            return None
        url = f"http://127.0.0.1:{port}"
        # Для своего локального сервера обходим прокси и обращаемся напрямую к loopback.
        opener = build_opener(ProxyHandler({}))
        with opener.open(Request(url + "/launcher/health"), timeout=2) as response:
            health = json.load(response)
        if health.get("instance") == state["instance"]:
            return url
    except (OSError, ValueError, KeyError, TypeError, AttributeError, URLError):
        pass
    return None


# Создаёт или читает локальный ключ сессии, запускает Flask на свободном loopback-порту
# и открывает браузер. После остановки закрывает сервер и удаляет своё состояние запуска.
def serve():
    from dotenv import load_dotenv
    from werkzeug.serving import make_server

    sys.path.insert(0, str(ROOT))
    from mesto import create_app

    INSTANCE.mkdir(parents=True, exist_ok=True)
    with startup_lock():
        url = existing_url()
        if url:
            webbrowser.open(url)
            return
        load_dotenv(ROOT / ".env")
        if not os.environ.get("SECRET_KEY"):
            key_path = INSTANCE / "secret.key"
            if not key_path.exists():
                descriptor = os.open(
                    key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
                )
                with os.fdopen(descriptor, "w") as stream:
                    stream.write(secrets.token_hex(32))
            os.environ["SECRET_KEY"] = key_path.read_text().strip()
        # Идентификатор экземпляра позволяет отличить повторное открытие от чужого сервера на том же порту.
        instance_id = secrets.token_hex(24)
        app = create_app(
            {
                "MANAGED_LAUNCH": True,
                "LAUNCH_INSTANCE": instance_id,
                "DATABASE": os.environ.get("DATABASE", str(INSTANCE / "mesto.sqlite3")),
                "IMPORT_DATA_DIR": str(ROOT / "data"),
            }
        )
        # Порт 0 просит ОС выбрать свободный порт; loopback оставляет сайт доступным на этом компьютере.
        server = make_server("127.0.0.1", 0, app, threaded=True)
        app.config["STOP_CALLBACK"] = server.shutdown
        state = {"port": server.server_port, "instance": instance_id}
        temporary = STATE_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps(state))
        temporary.replace(STATE_FILE)
    url = f"http://127.0.0.1:{server.server_port}"
    print(
        f"Roomly запущен. Открываем {url}\nОкно запуска можно свернуть. Завершить работу можно кнопкой на сайте.",
        flush=True,
    )
    if "--no-browser" not in sys.argv:
        browser_timer = Timer(0.1, webbrowser.open, args=(url,))
        browser_timer.daemon = True
        browser_timer.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if (
            STATE_FILE.exists()
            and json.loads(STATE_FILE.read_text()).get("instance") == instance_id
        ):
            STATE_FILE.unlink()


# Выбирает прямой запуск сервера либо подготовку venv с последующим запуском.
# На Windows родитель ждёт процесс, на Unix заменяет себя через execv.
def main():
    if "--serve" in sys.argv:
        serve()
        return
    with startup_lock():
        url = existing_url()
        if url:
            webbrowser.open(url)
            return
        python = prepare_environment()
    command = [str(python), str(Path(__file__).resolve()), "--serve", *sys.argv[1:]]
    if os.name == "nt":
        # На Windows окно запуска остаётся открытым, пока работает дочерний сервер.
        raise SystemExit(subprocess.call(command))
    os.execv(str(python), command)


if __name__ == "__main__":
    main()
