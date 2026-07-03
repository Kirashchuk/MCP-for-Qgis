# Agro EO monitoring architecture — ASCII view

**Status:** current MVP architecture
**Updated:** 2026-07-03
**Notation:** the request used “ACMII”; this repository treats it as **ASCII**. No
separate ACMII software-architecture notation is assumed.

## System context

```text
  Internal operator                  Optional operator                  GIS QA
  +------------------+               +------------------+               +------------------+
  | Ukrainian web UI |               | Hermes Agent     |               | QGIS 3.20.1      |
  | browser          |               | MCP + cron       |               | Python 3.9.5     |
  +--------+---------+               +--------+---------+               +--------+---------+
           | HTTPS/localhost                  | stdio MCP                         | localhost JSON
           |                                  | typed tools only                  | + session token
  =========|==================================|===================================|===============
           |        TRUST BOUNDARY: application host                             |
           v                                  v                                   v
  +-----------------------------------------------------------------------------------------+
  |                         Agro EO modular monolith (Python 3.11+)                          |
  |                    FastAPI API/UI + scheduler + deterministic worker                     |
  +-----------------------------+-----------------------------+-----------------------------+
                                |                             |
                    outbound HTTPS, allowlisted     localhost TCP, token
                                |                             |
  ==============================|=============================|===============================
            EXTERNAL DATA       |                             |       QGIS PROCESS BOUNDARY
                                v                             v
       +-------------------------------+          +-------------------------------+
       | Copernicus Data Space         |          | qgis_mcp_bridge plugin        |
       | official STAC discovery       |          | safe typed vector operations  |
       +---------------+---------------+          | preview -> backup -> mutate   |
                       |                          +-------------------------------+
                       | exact product-id match
                       v
       +-------------------------------+
       | Earth Search metadata +       |
       | public Sentinel-2 L2A COGs    |
       +-------------------------------+
```

## Container/component view

```text
  +--------------------------------------------------------------------------------------+
  | FastAPI application                                                                 |
  |                                                                                      |
  |  +--------------------+   +--------------------+   +-------------------------------+ |
  |  | Web/API            |   | Typed MCP tools    |   | Auth + health                | |
  |  | fields/jobs/series |   | import/run/status  |   | Basic Auth / env secrets     | |
  |  | CSV/COG/PNG        |   | report/export      |   | /healthz + audit             | |
  |  +---------+----------+   +----------+---------+   +-------------------------------+ |
  |            |                         |                                             |
  |            +------------+------------+                                             |
  |                         v                                                          |
  |  +--------------------------------------------------------------------+            |
  |  | MonitoringService                                                  |            |
  |  | transaction boundaries / idempotent job key / provenance           |            |
  |  +-----------+-------------------------+------------------------------+            |
  |              |                         |                                           |
  |              v                         v                                           |
  |  +------------------------+  +----------------------------------------+             |
  |  | Field ingestion        |  | Scheduler + worker                     |             |
  |  | ZIP/GeoJSON/GPKG       |  | retry/backoff / job state / audit      |             |
  |  | Forward full-farm      |  +-------------------+--------------------+             |
  |  | stable UUIDv5          |                      |                                  |
  |  +-----------+------------+                      v                                  |
  |              |               +----------------------------------------+             |
  |              |               | Provider adapters                      |             |
  |              |               | mock | CDSE OAuth | CDSE+public COG    |             |
  |              |               +-------------------+--------------------+             |
  |              |                                   |                                  |
  |              |                                   v                                  |
  |              |               +----------------------------------------+             |
  |              |               | Deterministic EO pipeline              |             |
  |              |               | SCL mask -> clip -> indices -> COG     |             |
  |              |               | -> zonal stats -> rule-based alerts    |             |
  |              |               +-------------------+--------------------+             |
  |              |                                   |                                  |
  +--------------|-----------------------------------|----------------------------------+
                 |                                   |
                 v                                   v
       +----------------------+          +-------------------------------+
       | SQLite metadata MVP  |          | Local immutable-ish storage   |
       | fields/scenes/jobs   |          | imports / COGs / backups      |
       | stats/alerts/audit   |          | SHA-256 + provenance          |
       +----------------------+          +-------------------------------+
```

## Forward full-farm ingestion flow

```text
  canonical Forward 2023 Shapefile (read-only)
     .shp + .shx + .dbf + .prj + optional .cpg/.qpj
                         |
                         v
  validate sidecars + CRS + component SHA-256 manifest
                         |
                         v
  identify field code: Field_Name -> field-like Culture23 fallback
                         |
             +-----------+------------+
             |                        |
       identified field          unnamed geometry
             |                        |
             v                        v
  WGS84 derivative GeoJSON       exclusion report + audit
  (original remains unchanged)   (never presented as a field)
             |
             v
  generic FieldImporter -> make_valid -> geometry SHA-256 -> UUIDv5 field_id
             |
             v
  fields API -> whole-farm map -> scheduler AOI union -> scene processing
```

## Deterministic scene flow

```text
  CDSE STAC scene
        |
        +--> exact product URI match --> allowlisted public COG assets
                                             |
                                             v
       B02 B03 B04 B05 B08 B8A B11 + SCL window read for farm AOI
                                             |
                         same-time adjacent MGRS tile mosaic
                                             |
                         scale/offset + harmonize negative values
                                             |
                        +--------------------+---------------------+
                        |                                          |
                 spectral bands                            categorical SCL
                 bilinear to 10 m                          nearest to 10 m
                        |                                          |
                        +--------------------+---------------------+
                                             |
                   cloud/shadow/cirrus/snow/NoData mask
                                             |
                              clip independently by field
                                             |
                   RGB + NDVI/NDRE/NDMI/NDWI/EVI/SAVI COG
                                             |
                    statistics + provenance + explainable alerts
```

## Deployment states

```text
  CURRENT MVP                          PRODUCTION TARGET
  -------------------------------      ---------------------------------
  localhost                            HTTPS + DNS + reverse proxy
  one host / one SQLite writer    -->  PostGIS + migrations + roles/PITR
  local persistent COGs                object storage + lifecycle policy
  in-process scheduler                 separate bounded worker queue
  Basic Auth optional                  farm/user RBAC and tenant isolation
  workstation backup                   monitored off-host backup/restore
```

## Invariants

- Pixel mathematics and alert decisions never depend on an LLM.
- QGIS is used for QA/visualisation; heavy raster processing runs outside its GUI.
- External raster URLs must pass exact product matching and origin allowlisting.
- Raw farm inputs are never modified; every derivative records hashes and exclusions.
- Mutating QGIS tools require describe/preview, then backup and audit.
- A retry or repeated job must not duplicate scenes, COGs or statistics.
- Acquisition time and observed latency are displayed; the product is not called real-time.
