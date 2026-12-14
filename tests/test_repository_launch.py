# Интеграционные проверки запуска скачанного репозитория на Linux x64.
# Из PATH убран системный Python, сеть для загрузок недоступна; сайт должен использовать готовый ZIP.
# Проверяются повторный запуск, перенос папки, сохранение комнаты и отклонение повреждённого архива.

"""Verify fresh repository startup without a system Python or working Internet."""

import csv
import json
import platform
import re
import shutil
import subprocess
import sys
import time
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or platform.machine() != "x86_64",
    reason="This integration check uses the native Linux x64 bundle",
)


# Создаёт временную копию сайта, подключает локальный ZIP и оставляет в PATH только системные утилиты.
# В окружение тестового запуска не передаются пользовательские ключи и пути к рабочей базе.
@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "Roomly с пробелами"
    root.mkdir()
    for name in ("mesto", "data", "launcher"):
        shutil.copytree(
            ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__")
        )
    shutil.copy2(ROOT / "START-LINUX.sh", root)
    with (root / "launcher/bundles.csv").open() as stream:
        spec = next(
            row for row in csv.DictReader(stream) if row["target"] == "linux-x86_64"
        )
    (root / "portable").mkdir()
    (root / "portable" / spec["filename"]).symlink_to(
        ROOT / "portable" / spec["filename"]
    )
    tools = tmp_path / "system-tools-without-python"
    tools.mkdir()
    for name in (
        "sh",
        "dirname",
        "uname",
        "awk",
        "sha256sum",
        "mkdir",
        "mktemp",
        "unzip",
        "chmod",
        "rm",
    ):
        (tools / name).symlink_to(shutil.which(name))
    environment = {
        "PATH": str(tools),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HTTP_PROXY": "http://127.0.0.1:1",
        "HTTPS_PROXY": "http://127.0.0.1:1",
    }
    return root, spec, environment


# Запускает START-файл, ждёт instance/launcher.json и возвращает адрес локального сервера.
def launch(root, environment, log):
    process = subprocess.Popen(
        ["/bin/sh", str(root / "START-LINUX.sh"), "--no-browser"],
        cwd="/tmp",
        env=environment,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    state_path = root / "instance/launcher.json"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if state_path.exists():
            state = json.loads(state_path.read_text())
            return process, f"http://127.0.0.1:{state['port']}"
        if process.poll() is not None:
            raise AssertionError("Repository launcher exited before readiness")
        time.sleep(0.05)
    process.terminate()
    process.wait(timeout=10)
    raise AssertionError("Repository launch timed out")


# Создаёт комнату при первом запуске, переносит папку и запускает снова без исходного ZIP.
# Проверяет сохранение комнаты и повторное использование уже распакованного Python.
def test_repository_launch_reuses_offline_runtime_and_preserves_data(
    repository, tmp_path
):
    root, spec, environment = repository
    opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
    first_log = tmp_path / "first.log"
    second_log = tmp_path / "second.log"
    for number, log_path in enumerate((first_log, second_log)):
        with log_path.open("w") as log:
            process, base = launch(root, environment, log)
            try:
                with opener.open(base + "/resources/new", timeout=10) as response:
                    html = response.read().decode()
                assert "Roomly" in html
                token = re.search(r'name="csrf_token"\s+value="([^"]+)"', html).group(1)
                if number == 0:
                    form = {
                        "csrf_token": token,
                        "name": "Офлайн-комната",
                        "description": "Проверка сохранения данных",
                        "kind": "room",
                        "capacity": "4",
                        "active": "1",
                    }
                    with opener.open(
                        Request(base + "/resources/new", data=urlencode(form).encode()),
                        timeout=10,
                    ) as response:
                        assert response.status == 200
                with opener.open(base + "/resources", timeout=10) as response:
                    assert "Офлайн-комната" in response.read().decode()
                with opener.open(
                    Request(
                        base + "/launcher/stop",
                        data=urlencode({"csrf_token": token}).encode(),
                    ),
                    timeout=10,
                ) as response:
                    assert response.status == 200
                assert process.wait(timeout=10) == 0
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
        if number == 0:
            # Для повторного запуска не нужны ни исходный ZIP, ни системный Python.
            (root / "portable" / spec["filename"]).unlink()
            moved = root.with_name("Перенесённый Roomly")
            root.rename(moved)
            root = moved
    assert "Preparing the included" in first_log.read_text()
    assert "Preparing the included" not in second_log.read_text()
    assert (root / "instance/mesto.sqlite3").is_file()


# Подменяет архив повреждённым файлом: запуск должен остановиться до создания пользовательской базы.
def test_repository_launch_rejects_corrupt_bundle(repository):
    root, spec, environment = repository
    archive = root / "portable" / spec["filename"]
    archive.unlink()
    archive.write_bytes(b"corrupt bundled environment")
    result = subprocess.run(
        ["/bin/sh", str(root / "START-LINUX.sh"), "--no-browser"],
        check=False,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "checksum verification failed" in result.stdout
    assert not (root / "instance").exists()
