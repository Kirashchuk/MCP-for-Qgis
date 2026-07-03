# Feature specification: full Forward farm ingestion

**Status:** Implemented and validated
**Date:** 2026-07-03

## User outcome

An operator can start the monitoring MVP against the canonical `Forward 2023`
Shapefile and see every identifiable Forward field on the dashboard, rather than
the first polygon only. The canonical source remains byte-for-byte unchanged.

## Source facts

- Canonical dataset: `C:\Users\user\Desktop\Агро\Shape QGIS Migration\Forward 2023.shp`.
- CRS: EPSG:32636.
- Source features: 51 polygons.
- Features with a field identifier: 45.
- Unlabelled overlapping/reference geometries: 6; these are not silently treated
  as fields and are recorded in the exclusion report.
- Two identifiable records use a field code in `Culture23` because `Field_Name`
  is empty.
- Three source geometries are invalid; two belong to identifiable fields and must
  pass through the existing deterministic `make_valid` path.

## Functional requirements

1. Validate `.shp`, `.shx`, `.dbf`, `.prj`; record optional `.cpg` and `.qpj`.
2. Hash every source component without modifying it.
3. Select the field name from `Field_Name`; only use `Culture23` as a fallback
   when it matches a Forward field-code pattern.
4. Write a separate WGS84 GeoJSON derivative with source provenance.
5. Import through the generic field importer, preserving stable UUIDv5 field IDs,
   duplicate detection, geometry repair, audit and immutable source copies.
6. Return source/included/excluded/invalid counts and total imported hectares.
7. Repeating the preparation/import must insert zero new rows.
8. The local demo and live-start script must automatically prepare the complete
   Forward dataset when the canonical source is available.
9. A new default live runtime must not duplicate the earlier single-field review
   runtime.

## Acceptance criteria

- Fresh runtime contains 45 Forward field geometries and one farm.
- Dashboard field counter and map expose all 45 records.
- Source file component hashes are unchanged after import.
- Rerun reports 45 duplicates and no inserts.
- Exclusion report contains six unlabelled source indices.
- Tests cover sidecars, fallback naming, invalid geometry repair, source
  preservation and idempotency.
- At least one complete EO job processes the full imported set, producing
  `45 × 7` assets and `45 × 6` statistics per scene.
- Adjacent MGRS products from the same acquisition are mosaicked before clipping,
  so each field has one observation per acquisition rather than tile duplicates.

## Non-goals

- Inferring identities for unlabelled overlapping polygons.
- Reconciling the 2023 GIS area with the 2026 business-plan area without an
  agronomist-approved field register.
- Editing the canonical Shapefile.
