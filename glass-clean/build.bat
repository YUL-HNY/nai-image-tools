@echo off
cd /d "%~dp0"
python -m pip install --quiet pillow numpy pywebview pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --name GlassClean ^
  --icon "%~dp0icon.ico" ^
  --add-data "%~dp0ui;ui" ^
  --collect-submodules webview --exclude-module tkinter ^
  --distpath "%~dp0..\dist" --workpath "%TEMP%\gc_build" --specpath "%TEMP%\gc_build" ^
  main.py
echo.
echo Built: %~dp0..\dist\GlassClean.exe
