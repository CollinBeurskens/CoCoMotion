@echo off
cd /d "%~dp0"

if not exist "icon.ico" (
    echo ERROR: icon.ico not found in %~dp0
    pause
    exit /b 1
)

echo === Building CoCoMotion.exe ===
rmdir /s /q build 2>nul
rmdir /s /q dist 2>nul
del /q CoCoMotion.spec 2>nul
python -m PyInstaller --noconfirm --clean --onefile --noconsole ^
    --name CoCoMotion ^
    --icon="%~dp0icon.ico" ^
    --add-data "fonts;fonts" ^
    --add-data "icon.ico;." ^
    app.py

if not exist "dist\CoCoMotion.exe" (
    echo ERROR: PyInstaller build failed.
    pause
    exit /b 1
)

echo === Building installer ===
set "ISCC="
for %%P in (
    "%ProgramFiles%\Inno Setup 7\ISCC.exe"
    "%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe"
    "%ProgramFiles%\Inno Setup 6\ISCC.exe"
    "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
) do (
    if not defined ISCC if exist %%P set "ISCC=%%~P"
)

if not defined ISCC (
    echo ERROR: Inno Setup not found.
    echo Install Inno Setup 7 from https://jrsoftware.org/isdl.php
    pause
    exit /b 1
)

echo Using: %ISCC%
"%ISCC%" installer.iss

echo.
echo Done! Installer: %~dp0dist_installer\CoCoMotionSetup.exe
pause