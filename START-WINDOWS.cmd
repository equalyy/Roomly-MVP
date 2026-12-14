@echo off
setlocal
chcp 65001 >nul
rem Вход для запуска Roomly двойным щелчком в Windows.
rem PowerShell выбирает локальное окружение и запускает сайт без загрузки компонентов.
title Roomly
rem Путь берётся от расположения CMD, поэтому пробелы и кириллица в имени папки допустимы.
rem При ошибке окно останется открытым, чтобы можно было прочитать сообщение.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0launcher\start-windows.ps1" %*
if errorlevel 1 (
  echo.
  echo Roomly could not start. Check the error above.
  pause
)
