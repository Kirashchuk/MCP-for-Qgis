param(
    [ValidateSet("mock", "cdse", "cdse_cog")][string]$Provider = "mock",
    [string]$StartDate = "",
    [string]$EndDate = "",
    [double]$MaxCloudCover = 80
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) { throw "Run scripts\setup_server_venv.ps1 first." }
$arguments = @("-m", "codex_qgis_mcp.monitoring.worker", "--provider", $Provider, "--max-cloud-cover", [string]$MaxCloudCover)
if ($StartDate) { $arguments += @("--start-date", $StartDate) }
if ($EndDate) { $arguments += @("--end-date", $EndDate) }
& $python @arguments
