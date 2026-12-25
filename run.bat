@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1

set "SCRIPT_DIR=%~dp0"
if "%SCRIPT_DIR:~-1%"=="\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"
set "PYTHONPATH=%SCRIPT_DIR%\src;%PYTHONPATH%"
set "PY_CMD="

where py >nul 2>&1
if %ERRORLEVEL%==0 (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
    if !ERRORLEVEL!==0 (
        set "PY_CMD=py -3"
    )
)

if not defined PY_CMD (
    for /f "delims=" %%I in ('where python 2^>nul') do (
        if not defined PY_CMD (
            echo "%%I" | findstr /I /C:"\Microsoft\WindowsApps\" >nul
            if !ERRORLEVEL! neq 0 (
                "%%I" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
                if !ERRORLEVEL!==0 (
                    set "PY_CMD="%%I""
                )
            )
        )
    )
)

if not defined PY_CMD (
    for /f "delims=" %%I in ('where python3 2^>nul') do (
        if not defined PY_CMD (
            echo "%%I" | findstr /I /C:"\Microsoft\WindowsApps\" >nul
            if !ERRORLEVEL! neq 0 (
                "%%I" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
                if !ERRORLEVEL!==0 (
                    set "PY_CMD="%%I""
                )
            )
        )
    )
)

if not defined PY_CMD (
    echo [ERROR] Python 3.10+ not found. Please install Python from https://www.python.org/
    echo [HINT] If Python is already installed, disable the Microsoft Store App Execution Alias for python.exe/python3.exe.
    if "%~1"=="" pause
    exit /b 1
)

%PY_CMD% -m alioth_forge %*
set "EXIT_CODE=%ERRORLEVEL%"

if "%~1"=="" (
    echo.
    pause
)
exit /b %EXIT_CODE%
