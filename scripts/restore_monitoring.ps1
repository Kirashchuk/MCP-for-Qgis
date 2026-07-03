param([Parameter(Mandatory=$true)][string]$Backup, [string]$Destination = "")
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$backupPath = [IO.Path]::GetFullPath($Backup)
if (-not (Test-Path -LiteralPath $backupPath)) { throw "Backup not found: $backupPath" }
if (-not $Destination) { $Destination = Join-Path $repoRoot ("runtime\restored\monitoring-{0}" -f (Get-Date -Format "yyyyMMdd-HHmmss")) }
$destinationPath = [IO.Path]::GetFullPath($Destination)
if (Test-Path -LiteralPath $destinationPath) { throw "Destination already exists: $destinationPath" }
New-Item -ItemType Directory -Force -Path $destinationPath | Out-Null
Expand-Archive -LiteralPath $backupPath -DestinationPath $destinationPath
Write-Output $destinationPath
