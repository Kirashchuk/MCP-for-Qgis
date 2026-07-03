# Validation report — 2026-07-03

## Automated tests

- Python 3.11 server/unit/integration/e2e: `25 passed`.
- QGIS 3.20.1 / Python 3.9.5 plugin: `12 passed`.
- `pip check`: no broken requirements.
- `compileall`: passed.
- `git diff --check`: passed.
- Backup/restore smoke: a 644,666-byte archive restored the runtime into a new directory without overwriting the source. The restored database retained 1 field, 6 scenes, 42 assets, 36 statistics rows and 2 jobs.

The monitoring tests cover stable imports, ZIP sidecar rejection, upload limits, formulas, SCL/NoData statistics, RGB/index COG tags and hashes, provenance, alerts, idempotent reruns, failure preservation, OAuth token reuse, aligned Process API resampling requests, exact CDSE/Earth Search product matching, public COG origin allowlisting, scale/offset/harmonization, HTTP Basic Auth, HTTP routes, PNG overlays, CSV and GeoTIFF export.

## Live primary-source adapter check

The official CDSE STAC endpoint was queried on 2026-07-03 for the reviewed Forward field. A live `cdse_cog` job for 2026-07-01 through 2026-07-03 found two CDSE scenes and matched both exactly to Earth Search `s2:product_uri`; no official product was unmatched. Public COG window reads produced 14 active-version COG assets and 12 statistics rows. The latest acquisition is `2026-07-02T08:46:01.025000Z`; observed display latency was about 34 hours. This is real Sentinel-2 L2A data, not a fixture.

The direct authenticated Process API path remains verified with deterministic HTTP/GeoTIFF transport fixtures, including one cached token, explicit `harmonizeValues=true`, and separate bilinear/nearest requests. No deployment-owned CDSE client credentials are stored. Public COG mode applies asset scale/offset and the documented negative-reflectance clamp; algorithm `eo-indices-scl-v1.2.0` removed unbounded normalized-index artifacts found during live QA.

## Offline demo result

- Input: immutable WGS84 derivative of the first `Forward 2023.shp` polygon.
- Scenes: three deterministic, explicitly non-live mock observations.
- Output per job: (1 true-colour RGB + 6 indices) × 3 dates × 1 field = 21 COG/GeoTIFF assets and 18 statistics rows.
- Repeating the same job returns the same job id and does not increase scene, asset or statistic counts.
- Injected worker failure leaves all previous successful assets/statistics unchanged and records a failed job/audit event.

## Rendered UI QA

Target flow: `/monitoring` → dashboard renders → index/date change and job run → KPI, series and exports update.

| Check | Result |
|---|---|
| Page identity/title | Pass |
| Meaningful dashboard / no blank shell | Pass |
| Framework overlay | Pass (none) |
| Console errors/warnings | Pass (none) |
| RGB → NDVI interaction | Pass on live data; two real RGB observations rendered, then provider, scene, cloud/valid percentage, series and GeoTIFF URL changed |
| Job button | Pass; returned `completed` and refreshed acquisition state |
| Desktop 1280×720 | Pass; no horizontal overflow |
| Mobile 390×844 | Pass; single-column KPI/workspace, no horizontal overflow |
| External resource privacy | Pass; RGB/index imagery, vectors and CSS/JS are served only from `127.0.0.1`; no third-party tile layer |

The in-app browser's ARIA snapshot method was incompatible with its current backend, so bounded read-only DOM evaluation, console logs, locator interactions and screenshots were used instead. This did not affect application behavior.

## Hosting validation boundary

- The FastAPI host is running locally at `127.0.0.1:8765` in `cdse_cog` live mode; health reports `live_raster_processing=true`. Scheduler, two real RGB observations, PNG metadata, COG export and NDVI interaction passed. The scheduler thread is alive with a six-hour interval and a two-day lookback.
- Live scheduler job `3a7e3c4243e9444199f264bf776201f0` completed on algorithm `eo-indices-scl-v1.2.0`; active counts are 2 scenes, 14 assets and 12 statistics rows.
- Docker Desktop 4.80.0 and WSL 2.7.10.0 are installed. Container startup remains pending because AMD-V/SVM is disabled in UEFI (`Virtualization Enabled In Firmware: No`); Windows also requires a reboot after WSL installation. The native localhost deployment remains available meanwhile.
- Public Internet deployment still requires operator-owned DNS. Direct Process API mode requires CDSE OAuth, while the currently running exact-match public COG mode does not.
