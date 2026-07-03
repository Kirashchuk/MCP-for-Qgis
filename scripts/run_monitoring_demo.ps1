param([string]$Runtime = "")
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"

& powershell -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "setup_server_venv.ps1")

$env:QGIS_MONITOR_PROVIDER = "mock"
$env:QGIS_MONITOR_RUNTIME = if ($Runtime) { [IO.Path]::GetFullPath($Runtime) } else { Join-Path $repoRoot "runtime\monitoring-demo" }

& $python -m codex_qgis_mcp.monitoring.demo
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& $python -m codex_qgis_mcp.preview_server --host 127.0.0.1 --port 8765 --with-scheduler --scheduler-interval-seconds 21600
