@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
where py >nul 2>nul
if errorlevel 1 (
    echo Python launcher not found. Install Python 3.10 or newer from python.org.
    pause
    exit /b 1
)
py -3 -m pip install -r requirements.txt
if errorlevel 1 (
    echo Dependency installation failed. Check the network connection and Python installation.
    pause
    exit /b 1
)
py -3 launch_gui.py
if errorlevel 1 (
    echo The program could not start. See the error above.
    pause
    exit /b 1
)
endlocal
