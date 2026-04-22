# ADR-0001: Add The Business Plan As A Preview-Server Module

**Status:** Accepted
**Date:** 2026-04-08
**Deciders:** Local project maintainer

## Context

The project already has a local FastAPI preview server that combines a live QGIS map snapshot with browser-side inspection data.

The new requirement is to show the business plan from the workbook `БП ЧЕРНІГІВ 2026 23.03.26 СРЕДН.УРОЖ.xlsx` on the same page, above the map, without coupling the workbook rendering to the QGIS bridge.

The workbook also contains hidden sheets and hidden rows. The visible summary block that matches the requested layout is on the first visible worksheet, not on the first hidden worksheet in workbook order.

## Decision

Add a dedicated `BusinessPlanService` inside `codex_qgis_mcp` and expose it through a separate preview endpoint, `GET /api/business-plan`.

The service:

- reads the configured workbook path at preview-server runtime;
- selects the first visible worksheet by default, with optional override by environment variable or CLI argument;
- detects the top summary block server-side;
- respects hidden Excel rows and merged cells;
- serializes table content and lightweight style metadata for a generic HTML renderer.

The frontend remains a thin client that fetches the business-plan payload and renders it above the existing QGIS map layout.

## Options Considered

### Option A: Hardcode The Table In HTML
| Dimension | Assessment |
|-----------|------------|
| Complexity | Low |
| Cost | Low |
| Scalability | Low |
| Team familiarity | High |

**Pros:** Fastest to ship for one exact workbook snapshot.

**Cons:** Breaks as soon as the workbook changes, does not respect hidden rows, and duplicates business data in source code.

### Option B: Read Excel In The Preview Server And Render It Generically
| Dimension | Assessment |
|-----------|------------|
| Complexity | Medium |
| Cost | Low |
| Scalability | Medium |
| Team familiarity | Medium |

**Pros:** Keeps the workbook as the source of truth, survives workbook updates, and cleanly isolates QGIS from agronomic finance data.

**Cons:** Requires Excel parsing logic, style normalization, and a slightly richer browser renderer.

## Trade-off Analysis

Option B is the better fit because the requirement is about integrating a live workbook-derived module into the existing preview application, not about embedding a static mockup.

The extra implementation cost is justified by better maintainability:

- QGIS preview logic stays unchanged.
- Workbook parsing is encapsulated in one module.
- The page can refresh business-plan data independently from map data.

## Consequences

- The preview server now depends on `openpyxl`.
- Workbook availability becomes part of preview-server runtime configuration.
- The business plan can fail independently without taking down the QGIS preview page.

## Action Items

1. [x] Add a workbook reader and summary-table serializer.
2. [x] Expose a dedicated preview endpoint for business-plan data.
3. [x] Render the module above the map in the existing web UI.
4. [x] Add automated tests for workbook parsing and endpoint behavior.
