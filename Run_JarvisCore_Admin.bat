@echo off
setlocal
cd /d "%~dp0"

:: JarvisCore v13.5 - Official Windows UAC Administrator Launcher
:: Requests elevation via standard Windows UAC prompt (never bypasses UAC).

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting Administrator privileges via Windows UAC...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b 0
)

echo ========================================================
echo   JarvisCore v13.5 - Elevated Administrator Mode
echo ========================================================
echo.

if exist "%~dp0dist\JarvisCore\JarvisCore.exe" (
    echo [INFO] Launching packaged JarvisCore.exe as Administrator...
    start "" "%~dp0dist\JarvisCore\JarvisCore.exe"
) else (
    echo [INFO] Launching python main.py as Administrator...
    where pythonw >nul 2>nul
    if %errorlevel% equ 0 (
        start "" pythonw "%~dp0main.py"
    ) else (
        start "" python "%~dp0main.py"
    )
)

exit /b 0
