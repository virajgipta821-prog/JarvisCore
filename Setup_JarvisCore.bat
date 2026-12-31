@echo off
setlocal
cd /d "%~dp0"

echo ========================================================
echo   JarvisCore v14.3 - First-Time Setup Installer
echo ========================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python is not installed or not in PATH.
    echo Download Python 3.11+ from: https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during installation.
    pause
    exit /b 1
)

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
    echo [ERROR] Python 3.10 or newer is required.
    python --version
    pause
    exit /b 1
)

echo [1/4] Python detected:
python --version
echo.

echo [2/4] Upgrading pip and installing required packages...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo [WARNING] Some packages in requirements.txt failed to install.
    echo The setup wizard will report exactly what is missing.
)
echo.

echo [3/4] Running interactive first-time setup wizard...
python "%~dp0setup_wizard.py"
if errorlevel 1 (
    echo.
    echo [ERROR] Setup wizard exited with an error.
    pause
    exit /b 1
)

echo.
echo [4/4] Setup complete! You can now launch JarvisCore anytime with:
echo   python main.py                  (Standard mode)
echo   Run_JarvisCore_Admin.bat        (Elevated Admin mode)
echo   Build_JarvisCore_EXE.bat        (Build standalone .exe)
echo.
set /p LAUNCH_NOW="Launch JarvisCore now? (Y/N): "
if /i "%LAUNCH_NOW%"=="Y" (
    start "" pythonw "%~dp0main.py" 2>nul || start "" python "%~dp0main.py"
)
endlocal
