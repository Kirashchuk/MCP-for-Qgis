param(
    [string]$Runtime = "",
    [int]$Port = 8765,
    [int]$LookbackDays = 7,
    [double]$MaxCloudCover = 70
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
$runtimePath = if ($Runtime) { [IO.Path]::GetFullPath($Runtime) } else { Join-Path $repoRoot "runtime\monitoring-live" }

if (-not (Test-Path -LiteralPath $python)) {
    & powershell -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "setup_server_venv.ps1")
}
if (-not (Test-Path -LiteralPath (Join-Path $runtimePath "monitoring.sqlite3"))) {
    throw "Live runtime has no imported fields: $runtimePath. Start the dashboard with a new runtime, import the reviewed field ZIP/GeoJSON/GeoPackage, then run this command again."
}

$env:QGIS_MONITOR_PROVIDER = "cdse_cog"
$env:QGIS_MONITOR_RUNTIME = $runtimePath
$env:QGIS_MONITOR_SCHEDULER_LOOKBACK_DAYS = [string]$LookbackDays
$env:QGIS_MONITOR_SCHEDULER_MAX_CLOUD = [string]$MaxCloudCover
$env:CDSE_STAC_URL = "https://stac.dataspace.copernicus.eu/v1"
$env:EARTH_SEARCH_URL = "https://earth-search.aws.element84.com/v1"

& $python -m codex_qgis_mcp.preview_server --host 127.0.0.1 --port $Port --with-scheduler
