# Ejecuta una corrida de ingesta de noticias (Fase 3).
#
# Manual:
#   .\scripts\ingestar.ps1
#   .\scripts\ingestar.ps1 -Horas 72 -Limite 50
#
# Programado (una vez al día a las 07:00):
#   schtasks /create /tn "GeoDerecho ingesta" /sc daily /st 07:00 /tr "powershell -NoProfile -ExecutionPolicy Bypass -File D:\_Hechos\GeoDerecho\scripts\ingestar.ps1"
param(
  [int]$Horas = 48,
  [int]$Limite = 30
)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$env:PYTHONIOENCODING = "utf-8"
New-Item -ItemType Directory -Force -Path "logs" | Out-Null
$log = Join-Path "logs" ("ingesta_{0:yyyyMMdd}.log" -f (Get-Date))
Write-Output "→ Ingesta $(Get-Date -Format 'u') · últimas $Horas h · máx. $Limite notas"
& ".\.venv\Scripts\python.exe" -m pipeline.cli run --horas $Horas --limite $Limite *>&1 |
  Tee-Object -FilePath $log -Append
exit $LASTEXITCODE
