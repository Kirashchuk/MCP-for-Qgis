$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    throw "Virtual environment not found. Run scripts\setup_server_venv.ps1 first."
}

if (-not $env:QGIS_MCP_BUSINESS_PLAN_FILE) {
    $desktopDir = Join-Path $HOME "Desktop"
    if (Test-Path $desktopDir) {
        $xlsxFiles = @()
        $xlsxFiles += Get-ChildItem $desktopDir -File -Filter "*.xlsx" -ErrorAction SilentlyContinue
        Get-ChildItem $desktopDir -Directory -ErrorAction SilentlyContinue | ForEach-Object {
            $xlsxFiles += Get-ChildItem $_.FullName -File -Filter "*.xlsx" -ErrorAction SilentlyContinue
        }

        $candidate = $xlsxFiles |
            Where-Object { $_.Name -match "2026 23\.03\.26" } |
            Sort-Object LastWriteTime -Descending |
            Select-Object -First 1 -ExpandProperty FullName

        if ($candidate) {
            $env:QGIS_MCP_BUSINESS_PLAN_FILE = $candidate
        }
    }
}

if (-not $env:QGIS_MCP_BUSINESS_PLAN_SHEET) {
    $env:QGIS_MCP_BUSINESS_PLAN_SHEET = "bp 26"
}

& $python -m codex_qgis_mcp.preview_server @Args
