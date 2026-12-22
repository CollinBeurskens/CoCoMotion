@echo off
cd /d "%~dp0"
python -m pip install pyinstaller pywebview
python -m PyInstaller --noconfirm --onefile --noconsole --name CoCoMotion --icon="icon.ico" --add-data "fonts;fonts" --add-data "icon.ico;." app.py
pause