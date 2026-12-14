# Проверки сборщика офлайн-архивов: зависимости под разные системы,
# контрольные суммы Python, локальный запуск и исключение пользовательских данных из сборки.

from io import BytesIO

import pytest

from tools import build_portable


# Сверяет подбор зависимостей: colorama нужна Windows, Pillow входит в обе платформы.
def test_target_requirements_include_windows_dependencies():
    windows = build_portable.target_requirements("windows-x86_64")
    linux = build_portable.target_requirements("linux-x86_64")
    assert "colorama==0.4.6" in windows
    assert "colorama==0.4.6" not in linux
    assert "Pillow==13.0.0" in windows
    assert all(";" not in requirement for requirement in windows)


# Подменяет загрузку повреждёнными байтами и проверяет отказ без сохранения архива.
def test_runtime_checksum_failure_rejects_download(tmp_path, monkeypatch):
    monkeypatch.setattr(
        build_portable, "urlopen", lambda *args, **kwargs: BytesIO(b"invalid runtime")
    )
    record = {
        "target": "linux-x86_64",
        "filename": "runtime.tar.gz",
        "sha256": "0" * 64,
    }
    with pytest.raises(RuntimeError, match="SHA-256"):
        build_portable.verified_runtime(record, tmp_path)
    assert not (tmp_path / "runtime.tar.gz").exists()
    assert not (tmp_path / "runtime.tar.download").exists()


# Сгенерированные START-файлы должны использовать встроенный Python без сетевых команд.
def test_offline_launchers_use_only_bundled_python(tmp_path):
    for target in ["windows-x86_64", "macos-aarch64", "linux-x86_64"]:
        folder = tmp_path / target
        folder.mkdir()
        filename = build_portable.write_launcher(folder, target)
        text = (folder / filename).read_text()
        assert "portable.py" in text
        assert "runtime" in text and "python" in text
        assert "pip" not in text and "curl" not in text and "http" not in text
        assert " -I " in text


# Исправный кеш с правильной суммой используется без повторной загрузки.
def test_cached_runtime_is_verified_before_reuse(tmp_path, monkeypatch):
    archive = tmp_path / "runtime.tar.gz"
    archive.write_bytes(b"verified runtime")
    record = {
        "target": "linux-x86_64",
        "filename": archive.name,
        "sha256": build_portable.sha256(archive),
    }
    monkeypatch.setattr(
        build_portable,
        "urlopen",
        lambda *args, **kwargs: pytest.fail("cache should be reused"),
    )
    assert build_portable.verified_runtime(record, tmp_path) == archive


# В сборку попадают исходники и примеры, а база, секреты и кеши исключаются.
def test_bundle_copies_tracked_application_files(tmp_path):
    build_portable.copy_application(tmp_path)
    assert (tmp_path / "mesto" / "schema.sql").exists()
    assert (tmp_path / "data" / "resources.csv").exists()
    assert (tmp_path / "launcher" / "portable.py").exists()
    assert not (tmp_path / "instance").exists()
    assert not (tmp_path / ".env").exists()
    assert not list(tmp_path.rglob("__pycache__"))
