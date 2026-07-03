param(
    [string]$Runtime = "",
    [string]$Source = "C:\Users\user\Desktop\Агро\Shape QGIS Migration\Forward 2023.shp",
    [string]$FarmName = "Forward"
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
$runtimePath = if ($Runtime) { [IO.Path]::GetFullPath($Runtime) } else { Join-Path $repoRoot "runtime\monitoring-forward-live" }

if (-not (Test-Path -LiteralPath $python)) {
    & powershell -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "setup_server_venv.ps1")
}
& $python -m codex_qgis_mcp.monitoring.forward --runtime $runtimePath --source $Source --farm-name $FarmName
exit $LASTEXITCODE
