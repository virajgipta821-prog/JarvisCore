@echo off
setlocal
cd /d "%~dp0"

echo ========================================================
echo   JarvisCore v14.3 - Build Admin Setup Installer (.exe)
echo ========================================================
echo.

echo [1/3] Building Admin-only dist\JarvisCore\JarvisCore.exe ...
python -m PyInstaller --noconfirm --clean jarvis.spec
if errorlevel 1 (
    echo [ERROR] JarvisCore build failed.
    exit /b 1
)

echo [2/3] Packing dist\JarvisCore into JarvisCore_payload.zip ...
if exist "JarvisCore_payload.zip" del /Q "JarvisCore_payload.zip"
powershell -NoProfile -Command "Compress-Archive -Path 'dist\JarvisCore\*' -DestinationPath 'JarvisCore_payload.zip' -CompressionLevel Optimal -Force"
if errorlevel 1 (
    echo [ERROR] Failed to pack payload zip.
    exit /b 1
)

echo [3/3] Building standalone Admin JarvisCore_Setup.exe ...
python -m PyInstaller --noconfirm --clean --distpath dist_setup setup_exe.spec
if errorlevel 1 (
    echo [ERROR] Setup.exe build failed.
    exit /b 1
)

echo.
echo [SUCCESS] Built: %~dp0dist_setup\JarvisCore_Setup.exe
endlocal
