# Инструмент разработчика для подготовки готовых ZIP-сборок под разные системы.
# Скачивает проверенный Python, подбирает бинарные библиотеки нужной архитектуры и упаковывает сайт.
# Обычный пользователь запускает уже готовую сборку через START-файл, этот модуль при этом не нужен.

"""Build relocatable offline ZIPs from verified Python runtimes and binary wheels."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.markers import default_environment
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_BASE = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261124/"
)
# Теги wheel определяют совместимость бинарных библиотек с системой и архитектурой целевой сборки.
PLATFORMS = {
    "windows-x86_64": ["win_amd64"],
    "windows-aarch64": ["win_arm64"],
    "windows-i686": ["win32"],
    "macos-x86_64": ["macosx_10_13_x86_64"],
    "macos-aarch64": ["macosx_11_0_arm64"],
    "linux-x86_64": [
        "manylinux_2_28_x86_64",
        "manylinux_2_27_x86_64",
        "manylinux_2_17_x86_64",
        "manylinux2014_x86_64",
    ],
    "linux-aarch64": [
        "manylinux_2_28_aarch64",
        "manylinux_2_27_aarch64",
        "manylinux_2_17_aarch64",
        "manylinux2014_aarch64",
    ],
}


# Считает контрольную сумму файла порциями, не загружая весь архив в оперативную память.
def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# Оценивает маркеры requirements.txt для целевой системы, а не системы сборщика.
# Например, зависимость colorama включается только в Windows-сборки.
def target_requirements(target):
    system, architecture = target.split("-", 1)
    environment = default_environment()
    environment.update(
        {
            "platform_system": {
                "windows": "Windows",
                "macos": "Darwin",
                "linux": "Linux",
            }[system],
            "sys_platform": {"windows": "win32", "macos": "darwin", "linux": "linux"}[
                system
            ],
            "os_name": "nt" if system == "windows" else "posix",
            "platform_machine": architecture,
            "python_version": "3.12",
            "python_full_version": "3.12.16",
        }
    )
    selected = []
    for line in (ROOT / "requirements.txt").read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        requirement = Requirement(line)
        if requirement.marker is None or requirement.marker.evaluate(environment):
            selected.append(str(requirement).split(";", 1)[0].strip())
    return selected


# Повторно использует кеш Python только при совпадении SHA-256.
# Новая загрузка сначала проверяется во временном файле и лишь затем становится доступной сборщику.
def verified_runtime(record, cache):
    archive = cache / record["filename"]
    if archive.exists() and sha256(archive) == record["sha256"]:
        return archive
    temporary = archive.with_suffix(".download")
    print(f"Download verified Python for {record['target']}", flush=True)
    try:
        with (
            urlopen(RUNTIME_BASE + record["filename"], timeout=120) as source,
            temporary.open("wb") as destination,
        ):
            shutil.copyfileobj(source, destination)
        if sha256(temporary) != record["sha256"]:
            raise RuntimeError(
                f"Python SHA-256 verification failed for {record['target']}"
            )
        temporary.replace(archive)
    finally:
        temporary.unlink(missing_ok=True)
    return archive


# Скачивает готовые wheel-пакеты нужной архитектуры и ставит их в папку сборки.
# Установка идёт из локального набора без сборки расширений; возвращаются имена и суммы wheel-файлов.
def install_packages(target, destination, cache, requirements):
    wheels = cache / "wheels" / target
    wheels.mkdir(parents=True, exist_ok=True)
    flags = [
        "--python-version",
        "312",
        "--implementation",
        "cp",
        "--abi",
        "cp312",
        "--only-binary=:all:",
    ]
    for platform in PLATFORMS[target]:
        flags.extend(["--platform", platform])
    base = [
        sys.executable,
        "-m",
        "pip",
        "--disable-pip-version-check",
        "--cache-dir",
        str(cache / "pip"),
    ]
    subprocess.run(
        [*base, "download", *flags, "--dest", str(wheels), *requirements], check=True
    )
    subprocess.run(
        [
            *base,
            "install",
            *flags,
            "--no-index",
            "--no-deps",
            "--no-compile",
            "--no-warn-script-location",
            "--ignore-installed",
            "--find-links",
            str(wheels),
            "--target",
            str(destination),
            *requirements,
        ],
        check=True,
    )
    # Консольные команды, созданные на машине сборки, в готовом приложении не используются.
    shutil.rmtree(destination / "bin", ignore_errors=True)
    return [
        {"filename": wheel.name, "sha256": sha256(wheel)}
        for wheel in sorted(wheels.glob("*.whl"))
    ]


# Генерирует START-файл отдельной сборки с относительным путём к её Python.
# Флаг -I изолирует импорт от системного окружения, -X utf8 включает предсказуемую кодировку.
def write_launcher(folder, target):
    if target.startswith("windows-"):
        name = "START-WINDOWS.cmd"
        text = "\r\n".join(
            [
                "@echo off",
                "setlocal",
                "chcp 65001 >nul",
                "title Roomly",
                '"%~dp0runtime\\python\\python.exe" -X utf8 -I "%~dp0launcher\\portable.py" %*',
                "if errorlevel 1 pause",
                "",
            ]
        )
    else:
        name = "START-MAC.command" if target.startswith("macos-") else "START-LINUX.sh"
        text = (
            "#!/bin/sh\n"
            "set -eu\n"
            'roomly_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)\n'
            'exec "$roomly_dir/runtime/python/bin/python3" -X utf8 -I "$roomly_dir/launcher/portable.py" "$@"\n'
        )
    (folder / name).write_bytes(text.encode("utf-8"))
    (folder / name).chmod(0o755)
    return name


# Копирует только отслеживаемые Git исходники приложения и учебные данные.
# Пользовательская база, секреты, кеши и локальное окружение в сборку не попадают.
def copy_application(destination):
    tracked = (
        subprocess.check_output(
            ["git", "ls-files", "-z", "--", "mesto", "data"], cwd=ROOT
        )
        .decode()
        .split("\0")
    )
    for name in filter(None, tracked):
        relative = Path(name)
        source = ROOT / relative
        if not source.resolve().is_relative_to(ROOT.resolve()):
            raise RuntimeError(f"Application file escapes the checkout: {relative}")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    (destination / "launcher").mkdir()
    for name in ("start.py", "portable.py"):
        shutil.copy2(ROOT / "launcher" / name, destination / "launcher" / name)
    shutil.copy2(ROOT / "requirements.txt", destination / "requirements.txt")


# Собирает приложение, Python и библиотеки в проверяемый ZIP для выбранной платформы.
# Записывает BUILD.json с происхождением компонентов и проверяет целостность ZIP перед завершением.
def build_bundle(target, version, output, cache, records):
    output.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    runtime = verified_runtime(records[target], cache)
    requirements = target_requirements(target)
    name = f"Roomly-{version}-{target}"
    with TemporaryDirectory(prefix=f"roomly-{target}-", dir=output) as temporary:
        folder = Path(temporary) / name
        folder.mkdir()
        copy_application(folder)
        (folder / "runtime").mkdir()
        with tarfile.open(runtime, "r:gz") as archive:
            archive.extractall(folder / "runtime", filter="data")
        wheels = install_packages(
            target, folder / "runtime" / "packages", cache, requirements
        )
        launcher = write_launcher(folder, target)
        info = {
            "version": version,
            "target": target,
            "python": "3.12.16",
            "offline": True,
            "source_commit": subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
            ).strip(),
            "runtime_sha256": records[target]["sha256"],
            "wheels": wheels,
        }
        (folder / "BUILD.json").write_text(
            json.dumps(info, ensure_ascii=False, indent=2) + "\n"
        )
        (folder / "README.txt").write_text(
            f"Roomly {version} — {target}\n\n"
            f"Полностью распакуйте архив в обычную папку с правом записи.\nОткройте {launcher} двойным щелчком.\n"
            "Браузер откроется автоматически. Python и библиотеки уже включены. Интернет для запуска не требуется.\n"
            "Окно запуска можно свернуть. Для остановки нажмите «Завершить работу» внизу сайта.\n\n"
            "Учебные примеры можно добавить через раздел «Импорт данных». Ваши записи и фотографии сохраняются в instance.\n"
            "Для переноса данных завершите работу и скопируйте папку instance в новую распакованную сборку.\n"
            "Перед обновлением сохраните резервную копию данных через «Выгрузка и очистка».\n\n"
            "Windows и macOS могут запросить подтверждение открытия скачанной программы. На Linux разрешите запуск исполняемых файлов.\n"
            "Устанавливать дополнительные компоненты или вводить команды для этой сборки не нужно.\n",
            encoding="utf-8-sig",
        )
        result = output / f"{name}.zip"
        temporary_zip = result.with_suffix(".zip.partial")
        try:
            with ZipFile(temporary_zip, "w", ZIP_DEFLATED, compresslevel=6) as archive:
                for path in sorted(folder.rglob("*")):
                    if path.is_symlink():
                        # Сохраняем содержимое ссылки, чтобы распаковка в Windows не требовала поддержки символьных ссылок.
                        if path.is_dir():
                            raise RuntimeError(
                                f"Unexpected directory symlink in runtime: {path.relative_to(folder)}"
                            )
                    if path.is_file():
                        archive.write(path, path.relative_to(folder.parent).as_posix())
            with ZipFile(temporary_zip) as archive:
                bad = archive.testzip()
                if bad:
                    raise RuntimeError(f"ZIP verification failed: {bad}")
            temporary_zip.replace(result)
        finally:
            temporary_zip.unlink(missing_ok=True)
    print(
        json.dumps(
            {
                "file": str(result),
                "bytes": result.stat().st_size,
                "sha256": sha256(result),
            }
        ),
        flush=True,
    )
    return result


# Разбирает параметры командной строки, проверяет версию и строит каждую указанную цель.
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=PLATFORMS, action="append", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    arguments = parser.parse_args()
    if not arguments.version or any(
        character
        not in "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.-"
        for character in arguments.version
    ):
        parser.error("Use a version containing letters, digits, dots and hyphens.")
    with (ROOT / "launcher" / "portable-runtimes.csv").open(newline="") as stream:
        records = {record["target"]: record for record in csv.DictReader(stream)}
    for target in arguments.target:
        build_bundle(
            target,
            arguments.version,
            arguments.output.resolve(),
            arguments.cache.resolve(),
            records,
        )


if __name__ == "__main__":
    main()
