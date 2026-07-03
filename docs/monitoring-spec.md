# Field monitoring MVP specification

## Data model and invariants

- `farm → fields`; each field has deterministic `field_id`, source SHA-256, normalized WGS84 geometry SHA-256 and computed hectares.
- `job ↔ scenes`; uniqueness is `(provider, external_id)`. A job key hashes provider, date/cloud filters, field geometry versions and algorithm version.
- `field × scene × index → asset + statistics`; unique constraints make reruns idempotent.
- Every asset records formula, source scene, acquisition time, processing baseline, band mapping, resampling, SCL mask, NoData policy and output SHA-256.
- Alert rules are deterministic and explain observed value, historical baseline, deviation and threshold.

## EO policy

Target grid is 10 m. B02/B03/B04/B08 are native 10 m. B05/B8A/B11 are resampled 20→10 m with bilinear interpolation. SCL is resampled with nearest-neighbour. Invalid SCL classes are `0 NoData`, `1 saturated/defective`, `3 cloud shadow`, `7 low-probability/unclassified cloud`, `8 medium cloud`, `9 high cloud`, `10 cirrus`, `11 snow/ice`. Invalid pixels and non-finite reflectance are excluded.

| Index | Formula |
|---|---|
| NDVI | `(B08-B04)/(B08+B04)` |
| NDRE | `(B8A-B05)/(B8A+B05)` |
| NDMI | `(B08-B11)/(B08+B11)` |
| NDWI | `(B03-B08)/(B03+B08)` (McFeeters-style water signal) |
| EVI | `2.5*(B08-B04)/(B08+6*B04-7.5*B02+1)` |
| SAVI | `1.5*(B08-B04)/(B08+B04+0.5)` (`L=0.5`) |

For public COG pixels, each asset's STAC `scale` and `offset` are applied and negative reflectance is clamped to zero. This explicitly matches the documented Sentinel Hub `harmonizeValues=true` default used by direct Process API mode. The policy, source asset URL, scale, offset and GSD are stored in provenance. Near-zero denominators become NoData. Per-index `valid_pixels` and `valid_percent` count only finite post-formula pixels. Normalized indices can saturate at -1 or 1 after negative-reflectance clamping; this is a quality signal to review RGB/EVI/SAVI, not evidence of a diagnosis.

Catalogue discovery uses the farm envelope rather than a detailed multi-polygon payload, because full-farm boundaries can exceed upstream WAF request limits. This is conservative: it can return extra products but cannot omit a product intersecting a field. Exact field geometries are still used for every pixel mask and clip. Adjacent MGRS products with the same acquisition time and processing baseline are mosaicked on the common 10 m grid before field clipping. Their CDSE item URLs, Earth Search item URLs and all per-band asset metadata remain separately recorded in each output's provenance.

Internal NoData is `NaN`; output GeoTIFF uses `-9999`; NoData is excluded from mean, median, min/max, p10/p90, standard deviation and valid pixel count.

## HTTP API

- `GET /monitoring`
- `POST /api/monitor/fields/import`
- `GET /api/monitor/fields`
- `POST /api/monitor/jobs`
- `GET /api/monitor/jobs/{job_id}`
- `GET /api/monitor/overview`
- `GET /api/monitor/series/{field_id}?index=NDVI`
- `GET /api/monitor/alerts`
- `GET /api/monitor/export/stats.csv`
- `GET /api/monitor/assets/{asset_id}`
- `GET /api/monitor/assets/{asset_id}/preview-meta`
- `GET /api/monitor/assets/{asset_id}/preview.png`
- `GET /api/monitor/qgis-qa-manifest`

## Typed MCP API for Hermes

`monitoring_status`, `monitoring_import_fields`, `monitoring_run_job`, `monitoring_job_status`, `monitoring_report`, `monitoring_qgis_qa_manifest`.

The mock provider is an offline fixture and is labelled as such in every report. `cdse_cog` uses official CDSE STAC discovery and accepts public Earth Search COGs only after exact `CDSE product id == s2:product_uri` matching and asset-origin allowlisting. Direct `cdse` mode uses official STAC discovery plus OAuth2 client-credentials access to Sentinel Hub Process API. Both align seven reflectance bands and SCL to the same 10 m UTM grid. A fixed-stretch true-colour COG (`R=B04, G=B03, B=B02`) is generated alongside the six index COGs. Missing credentials, a missing exact COG match or any alignment error fails closed and does not fabricate raster completion. Current public-COG algorithm version is `eo-indices-scl-v1.3.0`.
