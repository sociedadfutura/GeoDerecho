# Inicia el geoportal en http://127.0.0.1:8000
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"

& $py -m pip install --quiet fastapi "uvicorn[standard]" psycopg_pool

Set-Location $root
Write-Host "Geoportal: http://127.0.0.1:8000  (Ctrl+C para detener)" -ForegroundColor Cyan
& $py -m uvicorn portal.app:app --host 127.0.0.1 --port 8000 --reload
