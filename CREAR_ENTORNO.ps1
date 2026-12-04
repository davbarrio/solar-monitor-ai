$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path '.venv\Scripts\python.exe')) { py -3 -m venv .venv; if ($LASTEXITCODE -ne 0) { throw 'Error creando entorno' } }
& '.\.venv\Scripts\python.exe' -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Error instalando dependencias' }
if (-not (Test-Path config.json)) { Copy-Item config.example.json config.json }
if (-not (Test-Path .env)) { Copy-Item .env.ejemplo .env }
