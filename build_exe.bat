@echo off
setlocal
cd /d "%~dp0"

echo Installing/updating PyInstaller (optional, only needed to bundle a standalone .exe)...
py -3 -m pip install --upgrade pyinstaller || goto :error

echo Building dist\WakeFlow\WakeFlow.exe (onedir keeps plugins\ editable beside the .exe)...
py -3 -m PyInstaller --noconfirm --windowed --name WakeFlow main.py || goto :error

echo Copying plugins\ folder next to executable so you can drop in new plugins without rebuilding...
xcopy /E /I /Y plugins "dist\WakeFlow\plugins" >nul

echo.
echo Done! Run: dist\WakeFlow\WakeFlow.exe
pause
exit /b 0

:error
echo Build failed.
pause
exit /b 1
