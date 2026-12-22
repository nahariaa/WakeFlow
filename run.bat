@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>&1
if %errorlevel%==0 (
    py -3 "%~dp0main.py"
    exit /b %errorlevel%
)

where python >nul 2>&1
if %errorlevel%==0 (
    python "%~dp0main.py"
    exit /b %errorlevel%
)

echo Python 3 was not found in PATH.
echo Install Python 3.10+ from https://www.python.org/downloads/ (or run: winget install Python.Python.3.12)
pause
exit /b 1
