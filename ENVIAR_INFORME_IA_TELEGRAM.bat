@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" "INFORME_MANUAL_IA.py" --telegram --grafica
if errorlevel 1 (
  echo.
  echo ERROR: No se pudo completar el informe. Comprueba los mensajes anteriores.
)
echo.
pause
