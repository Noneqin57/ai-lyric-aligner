@echo off
chcp 65001 >nul 2>&1
title AutoKaraoke

echo ========================================
echo    AutoKaraoke
echo ========================================
echo.

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv not found
    echo Run: python -m venv .venv
    echo Then: pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)

if not exist "main.py" (
    echo [ERROR] main.py not found
    echo.
    pause
    exit /b 1
)

echo [INFO] Starting AutoKaraoke...
echo.

".venv\Scripts\python.exe" main.py

if %errorlevel% neq 0 (
    echo.
    echo [ERROR] Program exited with code %errorlevel%
    echo.
    pause
)
