# Threat model

## Assets and trust boundaries

- Farm boundaries may be commercially sensitive.
- CDSE/Planet credentials, QGIS bridge token and Hermes messaging credentials are secrets.
- QGIS GUI process is legacy Python 3.9.5 and must not host untrusted raster processing.
- Uploaded archives, external catalogue metadata and LLM prompts are untrusted inputs.

## Controls

| Threat | Control |
|---|---|
| ZIP traversal/decompression bomb | Resolve every member under a temporary root; bound upload and expanded size; require one Shapefile and mandatory sidecars. |
| Arbitrary code/shell through MCP | Fixed typed tools only; no `exec`, `eval`, subprocess or shell endpoint. Hermes uses an explicit MCP allowlist. |
| QGIS bridge exposure | Bind `127.0.0.1`, ephemeral token, explicit method dispatch, 8 MB response cap. Do not copy the token into prompts or logs. |
| Data corruption | Preserve original upload by SHA-256; normalized copy is separate; database writes are transactional; COGs are staged and hashed; QGIS mutations retain backup behavior. |
| Duplicate jobs/scenes | Deterministic job key, provider/external scene uniqueness and asset uniqueness constraints. |
| Secret leakage | Environment/secret store only; `.env` excluded; audit details never contain credential values. |
| Provider throttling/outage | Timeout, explicit failure state, retry/backoff requirement for live download adapter, no deletion of previous successful state. |
| Malicious external STAC asset / SSRF | CDSE remains authoritative; Earth Search must match the exact product URI; every raster URL must start with the fixed public Sentinel COG origin. |
| Prompt injection through Hermes | EO pipeline is deterministic; cron prompt is self-contained; tool allowlist excludes general terminal and field mutation. |
| Misinterpretation as diagnosis | UI/API disclaimer; alerts quote rule, baseline, threshold and scene URL. |
| Path traversal on asset download | Resolve the database path and require it to remain under the configured COG root. |
| Field-location leakage through web tiles | Default dashboard has no external basemap or analytics; it renders only local vectors and bundled assets. |
| Credential interception on a hosted UI | Basic Auth is optional locally and mandatory in documented hosting configuration; public compose terminates TLS through Caddy. Port 8765 binds to localhost only. |

## Residual risks

- SQLite is a single-host database; do not expose this deployment to concurrent remote writers.
- Local disks require tested encrypted backup and restore.
- Sentinel SCL can misclassify haze/cloud edges; the product is a review signal.
- Public Earth Search/COG service has no production SLA. Exact-match failure pauses that scene instead of falling back to a different product.
- Direct authenticated CDSE raster processing consumes account processing units; the credentialless live COG path is operationally validated separately.
