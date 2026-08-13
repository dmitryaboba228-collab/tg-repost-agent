@echo off
chcp 65001 >nul
rem Ставит агента в автозапуск Windows. Запускать от имени администратора.
rem Задача стартует при включении компьютера, до входа пользователя в систему.

net session >nul 2>&1
if errorlevel 1 (
    echo Нужны права администратора.
    echo Кликни по файлу правой кнопкой -^> «Запуск от имени администратора».
    pause
    exit /b 1
)

set TASK=TG Repost Agent
set SCRIPT=%~dp0run.bat

schtasks /Create /TN "%TASK%" /TR "\"%SCRIPT%\"" /SC ONSTART /RU SYSTEM /RL HIGHEST /F
if errorlevel 1 (
    echo Не удалось создать задачу.
    pause
    exit /b 1
)

echo.
echo Готово. Задача «%TASK%» создана и стартует при включении компьютера.
echo.
echo Запустить прямо сейчас:      schtasks /Run /TN "%TASK%"
echo Посмотреть состояние:        schtasks /Query /TN "%TASK%"
echo Остановить:                  schtasks /End /TN "%TASK%"
echo Убрать из автозапуска:       schtasks /Delete /TN "%TASK%" /F
echo.
echo Что делает агент — смотри в файле agent.log рядом с этим скриптом.
pause
