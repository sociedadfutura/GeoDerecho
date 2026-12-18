# Ejecuta la migración completa de forma idempotente.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"

Write-Host "1/3 Esquema y políticas…" -ForegroundColor Cyan
& $py (Join-Path $PSScriptRoot "apply_migrations.py")
if ($LASTEXITCODE -ne 0) { throw "Falló la migración SQL" }

Write-Host "2/3 Exportando geodatabase…" -ForegroundColor Cyan
& $py (Join-Path $root "migration\export_gdb.py")
if ($LASTEXITCODE -ne 0) { throw "Falló la exportación" }

Write-Host "3/3 Cargando en Supabase…" -ForegroundColor Cyan
& $py (Join-Path $root "migration\load_supabase.py")
if ($LASTEXITCODE -ne 0) { throw "Falló la carga" }

Write-Host "Listo." -ForegroundColor Green
