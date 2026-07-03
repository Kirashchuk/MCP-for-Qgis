param([string]$Destination = "")
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$source = if ($env:QGIS_MONITOR_RUNTIME) { [IO.Path]::GetFullPath($env:QGIS_MONITOR_RUNTIME) } else { Join-Path $repoRoot "runtime\monitoring" }
if (-not (Test-Path -LiteralPath $source)) { throw "Monitoring runtime not found: $source" }
if (-not $Destination) { $Destination = Join-Path $repoRoot ("runtime\backups\monitoring-{0}.zip" -f (Get-Date -Format "yyyyMMdd-HHmmss")) }
$destinationPath = [IO.Path]::GetFullPath($Destination)
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destinationPath) | Out-Null
Compress-Archive -LiteralPath $source -DestinationPath $destinationPath -CompressionLevel Optimal
Write-Output $destinationPath
