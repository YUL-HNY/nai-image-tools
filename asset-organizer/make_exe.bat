@echo off
chcp 65001 > nul
cd /d "%~dp0"
python -m PyInstaller --noconfirm asset_organizer.spec
pause
