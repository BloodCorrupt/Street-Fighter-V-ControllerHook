@echo off
setlocal
cd /d "%~dp0"

call "%~dp0build_proxy.bat"
if errorlevel 1 exit /b 1

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] python not found in PATH.
    exit /b 1
)

python -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo [Setup] Installing PyInstaller and requirements...
    python -m pip install -r requirements.txt pyinstaller
    if errorlevel 1 exit /b 1
)

echo [Build] Packaging SFVControllerHooker.exe and SFV_ControllerHooker_Setup.exe...
python "%~dp0build_exe.py"
if errorlevel 1 exit /b 1

echo [OK] Build complete! Check dist\SFV_ControllerHooker_Setup.exe
exit /b 0
