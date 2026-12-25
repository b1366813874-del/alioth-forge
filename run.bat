@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1

set "SCRIPT_DIR=%~dp0"
if "%SCRIPT_DIR:~-1%"=="\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"
set "PYTHONPATH=%SCRIPT_DIR%\src;%PYTHONPATH%"

where python >nul 2>&1
if %ERRORLEVEL%==0 (
    set "PY_CMD=python"
) else (
    where py >nul 2>&1
    if !ERRORLEVEL!==0 (
        set "PY_CMD=py -3"
    ) else (
        echo [ERROR] Python 3.10+ not found. Please install Python from https://www.python.org/
        if "%~1"=="" pause
        exit /b 1
    )
)

%PY_CMD% -m alioth_forge %*
set "EXIT_CODE=%ERRORLEVEL%"

if "%~1"=="" (
    echo.
    pause
)
exit /b %EXIT_CODE%
