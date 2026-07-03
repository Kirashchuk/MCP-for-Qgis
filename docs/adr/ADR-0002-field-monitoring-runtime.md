# ADR-0002: Local-first modular monolith for field monitoring

**Status:** Accepted
**Date:** 2026-07-03
**Deciders:** Internal GIS/EO and backend owners

## Context

The MVP monitors only one farm's fields, must run without cloud credits, preserve the existing QGIS 3.20.1 bridge, process rasters outside QGIS, and provide a deterministic, auditable path from scene to index and statistic. Direct CDSE Process API access is quota- and credential-bound; public Sentinel-2 COG access has no credential requirement but no production SLA. “Free hosting” commonly has ephemeral disks, sleeping workers, execution limits and no durable PostGIS/COG volume.

## Decision

Use a Python 3.11 modular monolith: FastAPI UI/API, a typed MCP surface, an idempotent in-process worker command, SQLite for the one-command MVP metadata, and local COG/GeoTIFF storage. Keep provider, persistence and worker boundaries explicit. Adopt PostGIS as the production spatial database when more than one operator, concurrent workers, server-side spatial queries, retention policies or HA are required.

QGIS remains a QA/visualisation client. Hermes may start jobs, query status, produce reports and deliver messages through allowlisted MCP tools. It never performs pixel math or decides alerts.

## Options considered

### Option A: Local-first modular monolith

| Dimension | Assessment |
|---|---|
| Complexity | Low/medium |
| Cost | No mandatory hosting cost |
| Scalability | One farm / one worker now; bounded vertical scaling |
| Durability | Local backup required |
| Team familiarity | High |

**Pros:** reproducible offline demo; local COGs; easy QGIS QA; secrets stay local; no free-tier eviction.
**Cons:** workstation uptime, backups and remote access are the operator's responsibility.

### Option B: Free-hosted API/worker

| Dimension | Assessment |
|---|---|
| Complexity | Medium/high |
| Cost | Nominally free, operational constraints externalized |
| Scalability | Platform-dependent |
| Durability | Often ephemeral without paid storage |
| Team familiarity | Medium |

**Pros:** remote access and managed TLS.
**Cons:** sleeping schedulers, CPU/time limits, egress limits, ephemeral COG storage, uncertain free PostGIS, and provider secrets in a third-party control plane.

### Database decision: SQLite/GeoPackage vs PostGIS

SQLite is accepted only for MVP orchestration metadata because it enables one-command startup and transactional idempotency. GeoPackage is retained for QGIS mutation backups and interchange, not as a multi-worker operational database. PostGIS is preferred for production because it provides spatial constraints/indexes, safe concurrent writers, server-side intersections, role-based access, backups/PITR and observability. The repository keeps GeoJSON geometry and SQL behind a service boundary so migration can be mechanical.

## Trade-off analysis

Local-first optimizes delivery certainty and auditability for one farm. It knowingly defers multi-user concurrency and managed availability. A free-hosted deployment is not “free” when durable raster storage, a non-sleeping scheduler and spatial database are required.

## Consequences

- One command can prepare fixtures and start the dashboard.
- Production deployment must add PostGIS migrations and object storage before horizontal workers.
- CDSE, Earth Search or public COG outages and cloud cover create explicit gaps, not synthetic observations.
- The dashboard always exposes acquisition time, provider and mock/live state.

## Action items

1. [x] Implement SQLite-backed vertical slice and local COG storage.
2. [x] Isolate provider, EO pipeline and UI/API modules.
3. [x] Add container hosting, TLS reverse-proxy override, persistent volumes and an in-process scheduler that preserves the single SQLite writer constraint.
4. [x] Add CDSE Sentinel Hub OAuth client-credentials flow with in-memory token reuse and AOI-only processing.
5. [x] Add credentialless live COG mode with authoritative CDSE discovery, exact product matching and origin allowlisting.
6. [ ] Add PostGIS repository implementation before multi-user or horizontally scaled deployment.
