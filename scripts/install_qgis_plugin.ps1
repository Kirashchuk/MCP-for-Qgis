$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$source = Join-Path $repoRoot "qgis_mcp_bridge"
$targetRoot = Join-Path $env:APPDATA "QGIS\QGIS3\profiles\default\python\plugins"
$target = Join-Path $targetRoot "qgis_mcp_bridge"
$tempTarget = Join-Path $targetRoot "qgis_mcp_bridge.__codex_install__"

if (-not (Test-Path $source)) {
    throw "Plugin source not found: $source"
}

New-Item -ItemType Directory -Force -Path $targetRoot | Out-Null
if (Test-Path $tempTarget) {
    Remove-Item -LiteralPath $tempTarget -Recurse -Force
}

Copy-Item -LiteralPath $source -Destination $tempTarget -Recurse -Force

if (Test-Path $target) {
    $existingRuntime = Join-Path $target "runtime"
    $stagedRuntime = Join-Path $tempTarget "runtime"
    if (Test-Path $existingRuntime) {
        Remove-Item -LiteralPath $stagedRuntime -Recurse -Force -ErrorAction SilentlyContinue
        Copy-Item -LiteralPath $existingRuntime -Destination $stagedRuntime -Recurse -Force
    }
    Remove-Item -LiteralPath $target -Recurse -Force
}

Move-Item -LiteralPath $tempTarget -Destination $target
New-Item -ItemType Directory -Force -Path (Join-Path $target "runtime") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $target "runtime\backups") | Out-Null

Write-Output "Installed plugin to $target"
