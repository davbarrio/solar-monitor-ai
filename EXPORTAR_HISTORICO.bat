@echo off
chcp 65001 >nul
cd /d "%~dp0"
".venv\Scripts\python.exe" "EXPORTAR_HISTORICO_SOLAR.py"
pause
