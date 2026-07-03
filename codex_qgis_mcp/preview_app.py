import base64
import binascii
import json
import os
import secrets
import tempfile
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from .business_plan import BusinessPlanService
from .bridge_client import BridgeClient, BridgeProtocolError, QgisBridgeError
from .snapshot_store import SnapshotStore


class MonitoringJobInput(BaseModel):
    provider: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    max_cloud_cover: float = Field(default=80.0, ge=0, le=100)


class PreviewViewInput(BaseModel):
    crs_authid: str
    extent: list[float]
    size: list[int]
    dpi: int = Field(default=96, ge=72, le=300)

    @model_validator(mode="after")
    def validate_lists(self):
        if len(self.extent) != 4:
            raise ValueError("extent must contain 4 numbers")
        if len(self.size) != 2:
            raise ValueError("size must contain 2 integers")
        if any(int(value) <= 0 for value in self.size):
            raise ValueError("size values must be positive")
        return self


class SnapshotRequest(BaseModel):
    view: PreviewViewInput
    visible_layer_ids: list[str]
    inspectable_layer_ids: list[str]

    @model_validator(mode="after")
    def validate_layer_ids(self):
        if any(not layer_id for layer_id in self.visible_layer_ids):
            raise ValueError("visible_layer_ids must contain non-empty strings")
        if any(not layer_id for layer_id in self.inspectable_layer_ids):
            raise ValueError("inspectable_layer_ids must contain non-empty strings")
        if any(layer_id not in self.visible_layer_ids for layer_id in self.inspectable_layer_ids):
            raise ValueError("inspectable_layer_ids must be a subset of visible_layer_ids")
        return self


def create_app(
    client: BridgeClient | None = None,
    snapshot_store: SnapshotStore | None = None,
    business_plan_service: BusinessPlanService | None = None,
    monitoring_service=None,
    monitoring_scheduler=None,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> FastAPI:
    bridge_client = client or BridgeClient()
    snapshot_db = snapshot_store or SnapshotStore()
    business_plan = business_plan_service or BusinessPlanService()
    monitor_instance = monitoring_service
    app = FastAPI(title="QGIS Local Preview", docs_url=None, redoc_url=None)
    web_user = os.environ.get("QGIS_MONITOR_WEB_USER")
    web_password = os.environ.get("QGIS_MONITOR_WEB_PASSWORD")
    if bool(web_user) != bool(web_password):
        raise RuntimeError("QGIS_MONITOR_WEB_USER and QGIS_MONITOR_WEB_PASSWORD must be configured together.")
    if web_password and len(web_password) < 16:
        raise RuntimeError("QGIS_MONITOR_WEB_PASSWORD must contain at least 16 characters.")

    web_root = Path(__file__).resolve().parent / "web"
    app.mount("/static", StaticFiles(directory=str(web_root)), name="static")

    @app.middleware("http")
    async def disable_preview_caching(request: Request, call_next):
        if web_user and request.url.path != "/healthz":
            authorization = request.headers.get("Authorization", "")
            authenticated = False
            if authorization.startswith("Basic "):
                try:
                    decoded = base64.b64decode(authorization[6:], validate=True).decode("utf-8")
                    supplied_user, supplied_password = decoded.split(":", 1)
                    authenticated = secrets.compare_digest(supplied_user, web_user) and secrets.compare_digest(
                        supplied_password, web_password
                    )
                except (binascii.Error, ValueError, UnicodeDecodeError):
                    authenticated = False
            if not authenticated:
                return Response(
                    content="Authentication required.", status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="Agro EO", charset="UTF-8"'},
                )
        response = await call_next(request)
        if request.url.path in {"/", "/monitoring"} or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        if request.url.path.endswith(".js") and response.headers.get("content-type") == "application/javascript":
            response.headers["content-type"] = "application/javascript; charset=utf-8"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    def _bridge_error_text(exc: Exception) -> str:
        return str(exc)

    def _monitor():
        nonlocal monitor_instance
        if monitor_instance is None:
            from .monitoring import MonitoringService
            monitor_instance = MonitoringService()
        return monitor_instance

    def _build_live_payload(
        payload: dict[str, Any],
        snapshot_id: str,
        created_at: str,
        source: str,
        live_error: str | None = None,
    ) -> dict[str, Any]:
        response = dict(payload)
        response["source"] = source
        response["snapshot_id"] = snapshot_id
        response["snapshot_created_at"] = created_at
        if live_error:
            response["live_error"] = live_error
        return response

    def _build_snapshot_response(
        snapshot_id: str,
        created_at: str,
        payload: dict[str, Any],
        source: str,
        live_error: str | None = None,
        fallback_warning: str | None = None,
    ) -> dict[str, Any]:
        warnings = list(payload.get("warnings", []))
        if fallback_warning:
            warnings.append(fallback_warning)
        response = {
            "snapshot_id": snapshot_id,
            "generated_at": created_at,
            "source": source,
            "snapshot_created_at": created_at,
            "view": payload["view"],
            "map_image_url": "/api/snapshots/{0}/map.png".format(snapshot_id),
            "feature_layers": payload.get("feature_layers", []),
            "warnings": list(dict.fromkeys(warnings)),
        }
        if live_error:
            response["live_error"] = live_error
        return response

    def _latest_qgis_bootstrap_or_raise(live_error: str) -> dict[str, Any]:
        cached = snapshot_db.get_latest_qgis_bootstrap()
        if cached is None:
            raise HTTPException(
                status_code=502,
                detail="Live QGIS bootstrap is unavailable and no cached bootstrap snapshot exists. {0}".format(
                    live_error
                ),
            )
        return _build_live_payload(
            cached["payload"],
            snapshot_id=cached["snapshot_id"],
            created_at=cached["created_at"],
            source="snapshot",
            live_error=live_error,
        )

    def _latest_qgis_snapshot_or_raise(live_error: str) -> dict[str, Any]:
        cached = snapshot_db.get_latest_qgis_snapshot()
        if cached is None:
            raise HTTPException(
                status_code=502,
                detail="Live QGIS snapshot is unavailable and no cached snapshot exists. {0}".format(live_error),
            )
        return _build_snapshot_response(
            snapshot_id=cached["snapshot_id"],
            created_at=cached["created_at"],
            payload=cached["payload"],
            source="snapshot",
            live_error=live_error,
            fallback_warning="Loaded the latest cached QGIS snapshot because the live session is unavailable.",
        )

    @app.get("/")
    def index():
        return FileResponse(web_root / "index.html")

    @app.get("/monitoring")
    def monitoring_index():
        return FileResponse(web_root / "monitoring.html")

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "server": "preview"}

    @app.get("/api/status")
    def status():
        try:
            session = bridge_client.call("qgis_session_status")
            connected = True
            error = None
        except (FileNotFoundError, BridgeProtocolError, QgisBridgeError) as exc:
            session = {}
            connected = False
            error = _bridge_error_text(exc)

        cached_qgis_snapshot = snapshot_db.get_latest_qgis_snapshot_meta()
        cached_business_plan = snapshot_db.get_latest_business_plan_meta()
        return {
            "server": {
                "host": host,
                "port": port,
                "version": "0.1.0",
            },
            "qgis": {
                "connected": connected,
                "bridge_status": session.get("bridge_status"),
                "session_id": session.get("session_id"),
                "qgis_version": session.get("qgis_version"),
                "project_name": session.get("project_name"),
                "project_path": session.get("project_path"),
                "error": error,
                "cached_snapshot_available": cached_qgis_snapshot is not None,
                "cached_snapshot_at": cached_qgis_snapshot["created_at"] if cached_qgis_snapshot else None,
            },
            "business_plan": {
                "cached_snapshot_available": cached_business_plan is not None,
                "cached_snapshot_at": cached_business_plan["created_at"] if cached_business_plan else None,
            },
        }

    @app.get("/api/bootstrap")
    def bootstrap():
        try:
            payload = bridge_client.call("qgis_preview_bootstrap")
        except (FileNotFoundError, BridgeProtocolError, QgisBridgeError) as exc:
            return _latest_qgis_bootstrap_or_raise(_bridge_error_text(exc))

        saved = snapshot_db.save_qgis_bootstrap(payload)
        return _build_live_payload(
            payload,
            snapshot_id=saved["snapshot_id"],
            created_at=saved["created_at"],
            source="live",
        )

    @app.get("/api/business-plan")
    def business_plan_payload():
        payload = business_plan.get_payload()
        if payload.get("available"):
            saved = snapshot_db.save_business_plan(payload)
            return _build_live_payload(
                payload,
                snapshot_id=saved["snapshot_id"],
                created_at=saved["created_at"],
                source="live",
            )

        cached = snapshot_db.get_latest_business_plan()
        if cached is None:
            unavailable = dict(payload)
            unavailable["source"] = "unavailable"
            unavailable["snapshot_id"] = None
            unavailable["snapshot_created_at"] = None
            return unavailable

        return _build_live_payload(
            cached["payload"],
            snapshot_id=cached["snapshot_id"],
            created_at=cached["created_at"],
            source="snapshot",
            live_error=payload.get("error"),
        )

    @app.post("/api/snapshot")
    def snapshot(request: SnapshotRequest):
        request_payload = request.model_dump()
        try:
            payload = bridge_client.call("qgis_preview_snapshot", request_payload)
            png_bytes = base64.b64decode(payload["png_base64"])
        except (FileNotFoundError, BridgeProtocolError, QgisBridgeError) as exc:
            return _latest_qgis_snapshot_or_raise(_bridge_error_text(exc))
        except Exception as exc:
            return _latest_qgis_snapshot_or_raise(
                "Bridge returned invalid preview PNG: {0}".format(exc)
            )

        snapshot_payload = {
            "view": payload["view"],
            "feature_layers": payload.get("feature_layers", []),
            "warnings": payload.get("warnings", []),
        }
        saved = snapshot_db.save_qgis_snapshot(request_payload, snapshot_payload, png_bytes)
        return _build_snapshot_response(
            snapshot_id=saved["snapshot_id"],
            created_at=saved["created_at"],
            payload=snapshot_payload,
            source="live",
        )

    @app.get("/api/snapshots/{snapshot_id}/map.png")
    def snapshot_image(snapshot_id: str):
        snapshot_record = snapshot_db.get_qgis_snapshot(snapshot_id)
        if snapshot_record is None:
            raise HTTPException(status_code=404, detail="Snapshot not found.")
        return Response(content=snapshot_record["png_bytes"], media_type="image/png")

    @app.get("/api/monitor/overview")
    def monitoring_overview():
        return _monitor().overview()

    @app.get("/api/monitor/health")
    def monitoring_health():
        payload = _monitor().health()
        return Response(
            content=json.dumps(payload, ensure_ascii=False),
            media_type="application/json",
            status_code=200 if payload["ok"] else 503,
        )

    @app.get("/api/monitor/scheduler")
    def monitoring_scheduler_status():
        if monitoring_scheduler is None:
            return {"enabled": False, "running": False}
        return monitoring_scheduler.status()

    @app.post("/api/monitor/scheduler/run-now")
    def monitoring_scheduler_run_now():
        if monitoring_scheduler is None:
            raise HTTPException(status_code=409, detail="In-process scheduler is not enabled.")
        result = monitoring_scheduler.run_now()
        return Response(
            content=json.dumps(result, ensure_ascii=False),
            media_type="application/json",
            status_code=202 if result["accepted"] else 409,
        )

    @app.get("/api/monitor/fields")
    def monitoring_fields():
        return _monitor().fields_geojson()

    @app.post("/api/monitor/fields/import")
    async def monitoring_import_fields(
        file: UploadFile = File(...),
        farm_name: str = Form(default="Демо-господарство"),
    ):
        suffix = Path(file.filename or "upload").suffix
        too_large = False
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as handle:
            temp_path = Path(handle.name)
            written = 0
            while chunk := await file.read(1024 * 1024):
                written += len(chunk)
                if written > _monitor().settings.max_upload_bytes:
                    too_large = True
                    break
                handle.write(chunk)
        if too_large:
            temp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=413, detail="Upload exceeds the configured size limit.")
        try:
            return _monitor().import_fields(temp_path, farm_name=farm_name, source_name=file.filename)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            temp_path.unlink(missing_ok=True)

    @app.post("/api/monitor/jobs")
    def monitoring_run_job(request: MonitoringJobInput):
        try:
            return _monitor().run_job(**request.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/monitor/jobs/{job_id}")
    def monitoring_job(job_id: str):
        payload = _monitor().get_job(job_id)
        if payload is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        return payload

    @app.get("/api/monitor/series/{field_id}")
    def monitoring_series(field_id: str, index: str = "NDVI"):
        if index.upper() not in {"TRUE_COLOR", "NDVI", "NDRE", "NDMI", "NDWI", "EVI", "SAVI"}:
            raise HTTPException(status_code=422, detail="Unsupported index.")
        return {"field_id": field_id, "index": index.upper(), "points": _monitor().time_series(field_id, index)}

    @app.get("/api/monitor/alerts")
    def monitoring_alerts():
        return {"alerts": _monitor().alerts()}

    @app.get("/api/monitor/export/stats.csv")
    def monitoring_export_csv():
        return Response(
            content="\ufeff" + _monitor().csv_export(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="field-monitoring-stats.csv"'},
        )

    @app.get("/api/monitor/assets/{asset_id}")
    def monitoring_asset(asset_id: str):
        asset = _monitor().asset(asset_id)
        if asset is None:
            raise HTTPException(status_code=404, detail="Asset not found.")
        return FileResponse(
            asset["path"],
            media_type="image/tiff",
            filename="{0}_{1}.tif".format(asset["field_id"], asset["index_name"].lower()),
            headers={"X-Content-SHA256": asset["sha256"], "X-Algorithm-Version": asset["algorithm_version"]},
        )

    @app.get("/api/monitor/assets/{asset_id}/preview-meta")
    def monitoring_asset_preview_meta(asset_id: str, max_size: int = 1200):
        preview = _monitor().asset_preview(asset_id, max_size=max_size)
        if preview is None:
            raise HTTPException(status_code=404, detail="Asset not found.")
        return {
            "bounds_wgs84": preview["bounds_wgs84"],
            "width": preview["width"],
            "height": preview["height"],
            "asset": preview["asset"],
            "image_url": "/api/monitor/assets/{0}/preview.png?max_size={1}".format(asset_id, max_size),
        }

    @app.get("/api/monitor/assets/{asset_id}/preview.png")
    def monitoring_asset_preview_png(asset_id: str, max_size: int = 1200):
        preview = _monitor().asset_preview(asset_id, max_size=max_size)
        if preview is None:
            raise HTTPException(status_code=404, detail="Asset not found.")
        return Response(
            content=preview["png"],
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=3600", "X-Content-SHA256": preview["asset"]["sha256"]},
        )

    @app.get("/api/monitor/qgis-qa-manifest")
    def monitoring_qgis_manifest(limit: int = 100):
        return _monitor().qgis_qa_manifest(limit=limit)

    return app


__all__ = ["MonitoringJobInput", "PreviewViewInput", "SnapshotRequest", "SnapshotStore", "create_app"]
