#!/bin/sh
# Офлайн-подготовка окружения для macOS и Linux. Выбирает архив из portable,
# однократно распаковывает Python и библиотеки, затем запускает текущие исходники сайта.
set -eu

# Путь вычисляется относительно самого скрипта, поэтому запуск не зависит от открытой папки терминала.
project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
# Определяем систему и процессор, чтобы взять совместимый локальный ZIP.
case "$(uname -s)" in
  Darwin) system=macos ;;
  Linux) system=linux ;;
  *) echo "Unsupported operating system."; exit 1 ;;
esac
case "$(uname -m)" in
  x86_64|amd64) architecture=x86_64 ;;
  arm64|aarch64) architecture=aarch64 ;;
  *) echo "Supported processors: x86_64 and ARM64."; exit 1 ;;
esac
target="$system-$architecture"
# Таблица bundles.csv содержит точное имя архива и ожидаемую контрольную сумму для каждой платформы.
filename=$(awk -F, -v target="$target" '$1 == target {print $2}' "$project_dir/launcher/bundles.csv")
checksum=$(awk -F, -v target="$target" '$1 == target {print $3}' "$project_dir/launcher/bundles.csv")
test -n "$filename" && test -n "$checksum"
# Распакованное окружение хранится отдельно от пользовательской базы; сумма в имени отличает версии.
cache_dir="$project_dir/.runtime/bundled"
cache_key=$(printf '%.12s' "$checksum")
runtime_dir="$cache_dir/$target-$cache_key"
python="$runtime_dir/python/bin/python3"

# Готовое окружение используется сразу. При первом открытии проверяется и распаковывается локальный архив.
if [ ! -x "$python" ] || [ ! -f "$runtime_dir/packages/flask/__init__.py" ]; then
  archive="$project_dir/portable/$filename"
  if [ ! -f "$archive" ]; then
    echo "The bundled environment is missing. Download and fully extract the repository ZIP."
    exit 1
  fi
  echo "Preparing the included Roomly environment. No Internet connection is needed."
  # Проверка целостности выполняется средствами Linux или macOS до извлечения исполняемых файлов.
  if command -v sha256sum >/dev/null 2>&1; then
    actual=$(sha256sum "$archive" | awk '{print $1}')
  else
    actual=$(shasum -a 256 "$archive" | awk '{print $1}')
  fi
  if [ "$actual" != "$checksum" ]; then
    echo "Environment checksum verification failed. Download the repository again."
    exit 1
  fi
  mkdir -p "$cache_dir"
  # Временная папка и trap не дают прерванной распаковке выглядеть готовым окружением.
  stage=$(mktemp -d "$cache_dir/stage.XXXXXX")
  trap 'rm -rf "$stage"' 0
  trap 'exit 1' HUP INT TERM
  bundle_name=${filename%.zip}
  # Из готовой сборки извлекается только runtime; сайт запускается из текущих исходников репозитория.
  unzip -q "$archive" "$bundle_name/runtime/*" -d "$stage"
  staged_runtime="$stage/$bundle_name/runtime"
  test -f "$staged_runtime/packages/flask/__init__.py"
  chmod u+x "$staged_runtime/python/bin/python3"
  # Готовая папка появляется атомарно; параллельный запуск может использовать результат первого.
  "$staged_runtime/python/bin/python3" -I -c '
import errno, os, sys
try:
    os.rename(sys.argv[1], sys.argv[2])
except OSError as error:
    if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
        raise
' "$staged_runtime" "$runtime_dir"
  rm -rf "$stage"
  trap - 0 HUP INT TERM
fi
# Передаём portable.py путь к библиотекам и запускаем встроенный Python в изолированном UTF-8-режиме.
export ROOMLY_RUNTIME_DIR="$runtime_dir"
exec "$python" -X utf8 -I "$project_dir/launcher/portable.py" "$@"
