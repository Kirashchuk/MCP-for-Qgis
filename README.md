# QGIS MCP Bridge for Codex

This project connects Codex to a live `QGIS 3.20.1` desktop session through a two-part bridge:

- `qgis_mcp_bridge/`: a QGIS desktop plugin running inside QGIS on the bundled Python `3.9.5`
- `codex_qgis_mcp/`: a separate MCP server and local web preview server running on system Python `3.11+`

The split is intentional. The current Python MCP SDK requires Python `>= 3.10`, while `QGIS 3.20.1` ships with Python `3.9.5`.

## What v1 supports

- Live QGIS session only
- Any loaded editable vector layer
- Scope targeting by all features, selected features, explicit feature ids, or QGIS expression
- Auto-backup to GeoPackage before mutating operations
- Area field calculation
- Attribute update / rename workflows
- Feature deletion

## Setup

### 1. Install the QGIS plugin

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_qgis_plugin.ps1
```

This copies [qgis_mcp_bridge](C:\Users\user\Desktop\MCP for QGIS\qgis_mcp_bridge) into:

`%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\qgis_mcp_bridge`

### 2. Create the server environment

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_server_venv.ps1
```

### 3. Start QGIS and load the plugin

Open QGIS `3.20.1`, enable `QGIS MCP Bridge` in Plugin Manager, and keep that QGIS session open.

When the plugin starts, it writes the live bridge connection file to:

`%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\qgis_mcp_bridge\runtime\connection.json`

### 4. Run the MCP server for Codex

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_mcp_server.ps1
```

Equivalent direct launch:

```powershell
.\.venv\Scripts\python.exe -m codex_qgis_mcp.server
```

### 5. Run the local web preview

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_web_preview.ps1
```

Equivalent direct launch:

```powershell
.\.venv\Scripts\python.exe -m codex_qgis_mcp.preview_server
```

The preview server binds to `127.0.0.1:8765` by default. Open:

`http://127.0.0.1:8765/`

The preview server now persists QGIS and Excel snapshots in SQLite so the UI can fall back to the latest saved data when either live source is unavailable.

## Codex MCP config example

```json
{
  "mcpServers": {
    "qgis": {
      "command": "C:\\Users\\user\\Desktop\\MCP for QGIS\\.venv\\Scripts\\python.exe",
      "args": ["-m", "codex_qgis_mcp.server"]
    }
  }
}
```

If needed, override the connection file path:

```powershell
$env:QGIS_MCP_CONNECTION_FILE = "C:\Users\user\AppData\Roaming\QGIS\QGIS3\profiles\default\python\plugins\qgis_mcp_bridge\runtime\connection.json"
```

## Exposed MCP tools

- `qgis_session_status`
- `qgis_list_layers`
- `qgis_describe_layer`
- `qgis_preview_scope`
- `qgis_add_field`
- `qgis_set_category_color`
- `qgis_calculate_area_field`
- `qgis_update_attribute`
- `qgis_delete_features`

## Example tasks for Codex

### Fill an area field

```text
Use qgis_calculate_area_field on layer "parcels" for all features, write the result into field "area_m2", create the field if it does not exist, and use unit "m2".
```

### Rename values in a field

```text
Use qgis_update_attribute on layer "buildings", field "name", scope expression "\"type\" = 'school'", mode "prefix", value "School: ".
```

### Delete a subset

```text
Use qgis_delete_features on layer "roads" for selected features.
```

## Tests

QGIS-side tests:

```powershell
& 'C:\Program Files\QGIS 3.20.1\bin\python-qgis.bat' -m unittest discover -s tests\qgis_plugin -p "test_*.py"
```

Server-side tests:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests\server -p "test_*.py"
```

## Local web preview

The web preview is a read-only hybrid viewer:

- QGIS renders the current map as a PNG snapshot so labels match the desktop session.
- The browser overlays GeoJSON features for click inspection only.
- Synchronization is manual through `Refresh from QGIS`.
- A separate Business Plan panel renders the summary block from a configured Excel workbook above the map.
- Successful QGIS bootstrap, QGIS map snapshots, and Excel payloads are stored in SQLite and reused as the latest fallback when the live QGIS bridge or workbook file cannot be reached.

By default the snapshot database is stored at:

`runtime\preview\snapshots.sqlite3`

Optional override:

```powershell
$env:QGIS_MCP_SNAPSHOT_DB = "C:\path\to\snapshots.sqlite3"
```

HTTP endpoints exposed by the preview server:

- `GET /`
- `GET /healthz`
- `GET /api/status`
- `GET /api/bootstrap`
- `GET /api/business-plan`
- `POST /api/snapshot`
- `GET /api/snapshots/{snapshot_id}/map.png`

### Business plan workbook configuration

The preview server reads the workbook path from `QGIS_MCP_BUSINESS_PLAN_FILE`.

Optional worksheet override:

```powershell
$env:QGIS_MCP_BUSINESS_PLAN_SHEET = "bp 26"
```

You can also pass both values through CLI arguments:

```powershell
.\.venv\Scripts\python.exe -m codex_qgis_mcp.preview_server --business-plan-file "C:\path\to\plan.xlsx" --business-plan-sheet "bp 26"
```

`scripts\run_web_preview.ps1` auto-detects the requested `БП ЧЕРНІГІВ 2026 23.03.26 СРЕДН.УРОЖ.xlsx` workbook on the local desktop and sets `QGIS_MCP_BUSINESS_PLAN_SHEET=bp 26` before launch when those values are not already provided.

## Operational notes

- Backups are written as `.gpkg` snapshots before every successful mutating operation.
- Recovery is manual through the returned `backup_path`.
- The bridge listens on `127.0.0.1` only and requires a session token from `connection.json`.
