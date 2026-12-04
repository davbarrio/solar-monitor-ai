@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv
  if errorlevel 1 goto error
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto error
if not exist config.json copy config.example.json config.json
if not exist .env copy .env.ejemplo .env
 echo Configura config.json antes de probar lecturas.
pause
exit /b 0
:error
 echo Instalacion incompleta. Revisa Python y pip.
pause
exit /b 1
