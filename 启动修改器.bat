@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "dist\东方栖霞园修改器.exe" (
    start "" "dist\东方栖霞园修改器.exe"
) else (
    python thbdb_trainer_gui.py
)
