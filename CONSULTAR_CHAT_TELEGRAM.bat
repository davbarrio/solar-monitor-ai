@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" "telegram_configurar.py" --chat-id
pause
