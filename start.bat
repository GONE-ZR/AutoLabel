@echo off
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found in PATH.
    echo Install Python 3.11+ and enable "Add python.exe to PATH", then retry.
    pause
    exit /b 1
)

python -c "import flask, waitress, PIL, numpy, qrcode, requests" >nul 2>nul
if errorlevel 1 (
    echo Installing core dependencies, please wait...
    python -m pip install -r requirements-core.txt
    if errorlevel 1 (
        echo [ERROR] Dependency install failed. Check network and retry.
        pause
        exit /b 1
    )
)

where pythonw >nul 2>nul
if errorlevel 1 (
    echo pythonw.exe was not found. Reinstall Python with the standard installer.
    pause
    exit /b 1
)

REM Start without a console window: pythonw + launcher.pyw (splash window).
start "" pythonw "launcher.pyw"
exit /b 0
