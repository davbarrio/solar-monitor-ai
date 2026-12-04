@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" "BOT_COMANDOS_TELEGRAM.py"
echo.
echo El receptor de comandos ha terminado. Revisa los errores arriba.
pause
