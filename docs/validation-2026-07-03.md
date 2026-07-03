# Validation report — 2026-07-03

## Automated tests

- Python 3.11 server/unit/integration/e2e: `28 passed`.
- QGIS 3.20.1 / Python 3.9.5 plugin: `12 passed`.
- `pip check`: no broken requirements.
- `compileall`: passed.
- `git diff --check`: passed.
- Backup/restore smoke: a 644,666-byte archive restored the runtime into a new directory without overwriting the source. The restored database retained 1 field, 6 scenes, 42 assets, 36 statistics rows and 2 jobs.

The monitoring tests cover stable imports, ZIP sidecar rejection, upload limits, formulas, SCL/NoData statistics, RGB/index COG tags and hashes, provenance, alerts, idempotent reruns, failure preservation, OAuth token reuse, aligned Process API resampling requests, exact CDSE/Earth Search product matching, public COG origin allowlisting, scale/offset/harmonization, HTTP Basic Auth, HTTP routes, PNG overlays, CSV and GeoTIFF export.

## Full Forward farm acceptance

- Canonical source: `Forward 2023.shp`, EPSG:32636, 51 source polygons.
- Imported: 45 identifiable fields; 6 unlabeled overlap/reference geometries were
  excluded and recorded; 2 identified invalid geometries were repaired.
- Imported GIS area after repair: 2696.12 ha. This is not silently reconciled to
  the 2026 plan/fact area without an approved field register.
- Source sidecars were SHA-256 checked before and after; no canonical file changed.
- Repeat preparation inserted zero fields and reported all 45 as duplicates.
- A detailed whole-farm STAC intersects payload was rejected by the upstream WAF;
  catalogue search now uses the conservative farm envelope while exact field
  geometries remain authoritative for pixel clipping.
- Four exact CDSE/Earth Search products across adjacent MGRS tiles were combined
  into two same-acquisition mosaics by algorithm `eo-indices-scl-v1.3.0`.
- Live output: 45 fields, 2 acquisition dates, 630 COG assets and 540 statistics
  rows. Every field has 14 assets and 12 statistics rows; minimum spatial coverage
  was 1050 pixels. Twelve statistics rows had zero valid pixels because of SCL/
  NoData quality, and remain explicit rather than interpolated.
- Mosaic provenance records two CDSE item URLs, two Earth Search item URLs and
  eight band/SCL assets per tile for every output.
- Repeating the live job reused 315 assets per mosaic scene and did not change
  field/scene/asset/statistic counts.

## Live primary-source adapter check

The official CDSE STAC endpoint was queried on 2026-07-03. The initial single-field check found two products for the local tile. The full Forward run found four exact CDSE/Earth Search product matches across two adjacent MGRS tiles and consolidated them into two acquisition mosaics. Public COG window reads produced 630 active-version COG assets and 540 statistics rows for 45 fields. The latest acquisition is `2026-07-02T08:46:01.025000Z`; observed display latency was about 36 hours at final QA. This is real Sentinel-2 L2A data, not a fixture.

The direct authenticated Process API path remains verified with deterministic HTTP/GeoTIFF transport fixtures, including one cached token, explicit `harmonizeValues=true`, and separate bilinear/nearest requests. No deployment-owned CDSE client credentials are stored. Public COG mode applies asset scale/offset and the documented negative-reflectance clamp introduced in v1.2; algorithm `eo-indices-scl-v1.3.0` adds conservative full-farm search geometry, adjacent-tile mosaics and complete multi-tile provenance.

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
| Full Forward map | Pass; 45 field options and 45 mapped field geometries |
| Mosaic dates | Pass; 2 dates, one observation per acquisition rather than duplicate MGRS tiles |
| Full-farm NDVI interaction | Pass; NDVI, quality metrics, series and COG URL rendered for the selected field |

The in-app browser's ARIA snapshot method was incompatible with its current backend, so bounded read-only DOM evaluation, console logs, locator interactions and screenshots were used instead. This did not affect application behavior.

## Hosting validation boundary

- The FastAPI host is running locally at `127.0.0.1:8765` in `cdse_cog` live mode; health reports `live_raster_processing=true`. It now serves the full Forward runtime: 45 fields, two real mosaicked RGB observations, 630 active COG assets and 540 statistics rows. PNG metadata, COG export and NDVI interaction passed. The scheduler thread is alive with a six-hour interval and a two-day lookback.
- Full-farm live job `1660edb05fe245d8a95ffca0a739c48f` completed on algorithm `eo-indices-scl-v1.3.0`; active counts are 2 scenes, 630 assets and 540 statistics rows.
- Docker Desktop 4.80.0 and WSL 2.7.10.0 are installed. Container startup remains pending because AMD-V/SVM is disabled in UEFI (`Virtualization Enabled In Firmware: No`); Windows also requires a reboot after WSL installation. The native localhost deployment remains available meanwhile.
- Public Internet deployment still requires operator-owned DNS. Direct Process API mode requires CDSE OAuth, while the currently running exact-match public COG mode does not.
