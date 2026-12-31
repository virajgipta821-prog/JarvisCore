@echo off
setlocal
cd /d "%~dp0"

echo ========================================================
echo   JarvisCore v11.0 - Standalone Windows .exe Builder
echo   Mode: PyInstaller --onedir --noconsole
echo ========================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python is not installed or not in PATH.
    pause
    exit /b 1
)

python -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo [INFO] Installing PyInstaller...
    python -m pip install pyinstaller
    if errorlevel 1 (
        echo [ERROR] Failed to install PyInstaller.
        pause
        exit /b 1
    )
)

echo [INFO] Building dist\JarvisCore\JarvisCore.exe ...
python -m PyInstaller --noconfirm --clean jarvis.spec
if errorlevel 1 (
    echo.
    echo [ERROR] Build failed. Check the messages above.
    pause
    exit /b 1
)

echo.
echo [SUCCESS] Build complete!
echo Output: %~dp0dist\JarvisCore\JarvisCore.exe
echo Note: Your data\jarvis.db and .env will be saved next to JarvisCore.exe.
echo.
pause
