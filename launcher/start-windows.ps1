# Windows-запуск без загрузок: определение архитектуры, проверка локального ZIP,
# распаковка готовых Python и библиотек и запуск текущего сайта. Используется START-WINDOWS.cmd.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
# При запуске из 32-битного процесса PROCESSOR_ARCHITEW6432 показывает настоящую архитектуру Windows.
$architecture = $env:PROCESSOR_ARCHITECTURE
if ($env:PROCESSOR_ARCHITEW6432) { $architecture = $env:PROCESSOR_ARCHITEW6432 }
$target = switch ($architecture) {
    'ARM64' { 'windows-aarch64' }
    'AMD64' { 'windows-x86_64' }
    'x86' { 'windows-i686' }
    default { throw "Unsupported Windows processor: $architecture" }
}
# Находим архив и ожидаемую сумму SHA-256 в таблице bundles.csv.
$spec = Import-Csv -LiteralPath (Join-Path $PSScriptRoot 'bundles.csv') |
    Where-Object { $_.target -eq $target }
if (!$spec) { throw "No bundled environment for $target." }
# Кеш зависит от целевой платформы и версии архива; повторный запуск пропускает распаковку.
$runtime = Join-Path $root ('.runtime\bundled\' + $target + '-' + $spec.sha256.Substring(0, 12))
$python = Join-Path $runtime 'python\python.exe'
$flask = Join-Path $runtime 'packages\flask\__init__.py'
if (!(Test-Path -LiteralPath $python) -or !(Test-Path -LiteralPath $flask)) {
    $archive = Join-Path $root ('portable\' + $spec.filename)
    if (!(Test-Path -LiteralPath $archive)) {
        throw 'The bundled environment is missing. Download and fully extract the repository ZIP.'
    }
    Write-Host 'Preparing the included Roomly environment. No Internet connection is needed.'
    # Повреждённый или неполный ZIP отклоняется до извлечения Python.
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $spec.sha256) {
        throw 'Environment checksum verification failed. Download the repository again.'
    }
    # Сначала распаковываем во временную папку, чтобы незавершённое окружение не использовалось повторно.
    $stage = Join-Path $root ('.runtime\stage.' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path (Split-Path -Parent $runtime) -Force | Out-Null
    New-Item -ItemType Directory -Path $stage -Force | Out-Null
    try {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $bundleName = [System.IO.Path]::GetFileNameWithoutExtension($spec.filename)
        # Из ZIP берём только runtime: приложение и его данные остаются в корневой папке репозитория.
        $prefix = $bundleName + '/runtime/'
        $zip = [System.IO.Compression.ZipFile]::OpenRead($archive)
        try {
            foreach ($entry in $zip.Entries) {
                if (!$entry.FullName.StartsWith($prefix, [StringComparison]::Ordinal) -or
                    $entry.FullName.EndsWith('/')) { continue }
                $destination = Join-Path $stage $entry.FullName.Substring($prefix.Length)
                [System.IO.Directory]::CreateDirectory([System.IO.Path]::GetDirectoryName($destination)) | Out-Null
                [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $destination)
            }
        } finally { $zip.Dispose() }
        $stagedRuntime = $stage
        if (!(Test-Path -LiteralPath (Join-Path $stagedRuntime 'python\python.exe')) -or
            !(Test-Path -LiteralPath (Join-Path $stagedRuntime 'packages\flask\__init__.py'))) {
            throw 'The bundled environment is incomplete.'
        }
        # Полностью подготовленная папка публикуется одной операцией; параллельные открытия переиспользуют её.
        try {
            [System.IO.Directory]::Move($stagedRuntime, $runtime)
        } catch {
            # Другой запуск мог уже опубликовать это же полностью готовое окружение.
            if (!(Test-Path -LiteralPath $python) -or !(Test-Path -LiteralPath $flask)) { throw }
        }
    } finally {
        if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
    }
}
# portable.py подключит эти библиотеки и вызовет сервер; код возврата передаётся CMD-запускателю.
$env:ROOMLY_RUNTIME_DIR = $runtime
& $python -X utf8 -I (Join-Path $PSScriptRoot 'portable.py') @args
exit $LASTEXITCODE
