# AGENTS.md

## Project Context

This project connects Codex to a live `QGIS 3.20.1` desktop session through a two-part bridge:

1. `qgis_mcp_bridge/`
   A QGIS plugin running inside QGIS on bundled Python `3.9.5`.
2. `codex_qgis_mcp/`
   A separate MCP server running on system Python `3.11+`.

The split exists because the MCP Python SDK requires `Python >= 3.10`, while `QGIS 3.20.1` ships with `Python 3.9.5`.

## What The System Does

The current version exposes MCP tools for a live QGIS session:

- inspect QGIS session status;
- list loaded vector layers;
- describe one layer;
- preview a scope before making changes;
- calculate polygon area into a field;
- update attribute values;
- delete features.

All mutating operations create a `GeoPackage` backup before editing data.

## ASCII Architecture Diagram

This bridge-level diagram is intentionally compact. The full Agro EO system,
trust boundaries, Forward ingestion flow, deterministic EO pipeline and
production target are documented in `docs/architecture-ascii.md`.

```text
                         +----------------------+
                         |      Codex / MCP     |
                         |   tools invocation   |
                         +----------+-----------+
                                    |
                                    | stdio
                                    v
                    +---------------+----------------+
                    |      codex_qgis_mcp/          |
                    |  Python 3.11+ MCP server      |
                    |  - server.py                  |
                    |  - bridge_client.py           |
                    +---------------+----------------+
                                    |
                                    | JSON over TCP
                                    | 127.0.0.1 + token
                                    v
                    +---------------+----------------+
                    |      qgis_mcp_bridge/         |
                    |   QGIS plugin, Python 3.9.5   |
                    |  - plugin.py                  |
                    |  - bridge_server.py           |
                    +---------------+----------------+
                                    |
                                    | QGIS API
                                    v
                         +----------+-----------+
                         |     Live QGIS 3.20   |
                         |   vector layers only |
                         +----------+-----------+
                                    |
                                    | backup before mutate
                                    v
                         +-----------------------+
                         | runtime/backups/*.gpkg|
                         +-----------------------+
```

## Main Directories

```text
codex_qgis_mcp/
  bridge_client.py   Reads connection.json and calls the live bridge
  server.py          Defines MCP tools
  __main__.py        Server entry point

qgis_mcp_bridge/
  plugin.py          QGIS GUI plugin bootstrap
  bridge_server.py   TCP bridge, handlers, backup, mutations
  metadata.txt       QGIS plugin metadata

scripts/
  install_qgis_plugin.ps1   Copies plugin into the QGIS profile
  setup_server_venv.ps1     Creates .venv and installs the package
  run_mcp_server.ps1        Starts the MCP server

tests/
  qgis_plugin/       QGIS-side tests via python-qgis
  server/            MCP server and bridge client tests
```

## Data Flow

1. Codex calls a tool defined in `codex_qgis_mcp/server.py`.
2. `BridgeClient` reads `connection.json`.
3. The MCP server sends a JSON request to the QGIS plugin over local TCP.
4. `BridgeService` in QGIS executes the requested operation.
5. Mutating operations create a `.gpkg` backup first.
6. The QGIS plugin returns a JSON response to the MCP server.

## Supported MCP Tools

- `qgis_session_status`
- `qgis_list_layers`
- `qgis_describe_layer`
- `qgis_preview_scope`
- `qgis_calculate_area_field`
- `qgis_update_attribute`
- `qgis_delete_features`

## Supported Scope Types

- `all`
- `selected`
- `feature_ids`
- `expression`

## Current Constraints

- supports only a live desktop session of `QGIS 3.20.1`;
- works only with valid vector layers;
- area calculation works only for polygon layers;
- the bridge listens only on `127.0.0.1`;
- access requires the session token from `connection.json`;
- backup recovery is manual.

## Run Commands

### Install QGIS plugin

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_qgis_plugin.ps1
```

### Prepare the MCP server venv

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_server_venv.ps1
```

### Run the MCP server

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_mcp_server.ps1
```

Direct launch:

```powershell
.\.venv\Scripts\python.exe -m codex_qgis_mcp.server
```

## Tests

### Server-side tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests\server -p "test_*.py"
```

### QGIS-side tests

```powershell
& 'C:\Program Files\QGIS 3.20.1\bin\python-qgis.bat' -m unittest discover -s tests\qgis_plugin -p "test_*.py"
```

## Technical Stack

- `Python 3.11+` for the MCP server
- `Python 3.9.5` inside `QGIS 3.20.1`
- `MCP Python SDK` via `mcp.server.fastmcp`
- `Pydantic v2` for input models
- `QGIS Python API` via `qgis.core`
- `PyQt / Qt Network` for plugin UI and TCP transport
- `JSON` for inter-process payloads
- local `TCP sockets` on `127.0.0.1`
- `PowerShell` for setup and run scripts
- `unittest` for automated tests
- `GeoPackage (.gpkg)` for backups

## Important Files

- `README.md` - user-facing setup and usage notes
- `pyproject.toml` - Python package metadata and dependencies
- `codex_qgis_mcp/server.py` - MCP tool layer
- `codex_qgis_mcp/bridge_client.py` - local bridge client
- `qgis_mcp_bridge/bridge_server.py` - QGIS bridge business logic
- `qgis_mcp_bridge/plugin.py` - plugin lifecycle in QGIS

## Current Local Baseline

At the time this file was created, local tests passed:

- server tests: `3/3 OK`
- QGIS plugin tests: `4/4 OK`
