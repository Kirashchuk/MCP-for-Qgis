import base64
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from .business_plan import BusinessPlanService
from .bridge_client import BridgeClient, BridgeProtocolError, QgisBridgeError
from .snapshot_store import SnapshotStore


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
    host: str = "127.0.0.1",
    port: int = 8765,
) -> FastAPI:
    bridge_client = client or BridgeClient()
    snapshot_db = snapshot_store or SnapshotStore()
    business_plan = business_plan_service or BusinessPlanService()
    app = FastAPI(title="QGIS Local Preview", docs_url=None, redoc_url=None)

    web_root = Path(__file__).resolve().parent / "web"
    app.mount("/static", StaticFiles(directory=str(web_root)), name="static")

    @app.middleware("http")
    async def disable_preview_caching(request: Request, call_next):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        if request.url.path.endswith(".js") and response.headers.get("content-type") == "application/javascript":
            response.headers["content-type"] = "application/javascript; charset=utf-8"
        return response

    def _bridge_error_text(exc: Exception) -> str:
        return str(exc)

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

    return app


__all__ = ["PreviewViewInput", "SnapshotRequest", "SnapshotStore", "create_app"]
