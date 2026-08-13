@echo off
chcp 65001 >nul
rem Запуск агента с автоматическим перезапуском при падении.
rem Работает и вручную (двойной клик), и как задача Планировщика.

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Не найдено окружение .venv
    echo Создай его: python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

:loop
echo [%date% %time%] запускаю агента
".venv\Scripts\python.exe" main.py
echo [%date% %time%] агент остановился (код %errorlevel%), перезапуск через 15 секунд
timeout /t 15 /nobreak >nul
goto loop
