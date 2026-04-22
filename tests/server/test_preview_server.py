import base64
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook

from codex_qgis_mcp.bridge_client import QgisBridgeError
from codex_qgis_mcp.business_plan import BusinessPlanService, SUMMARY_END_MARKER
from codex_qgis_mcp.preview_app import SnapshotStore, create_app


class _MockBridgeClient:
    def __init__(self, responses=None, errors=None):
        self.responses = responses or {}
        self.errors = errors or {}
        self.calls = []

    def call(self, method, params=None):
        self.calls.append((method, params))
        if method in self.errors:
            raise self.errors[method]
        return self.responses[method]


class PreviewServerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="preview_store_")
        self.store = SnapshotStore(db_path=Path(self.temp_dir.name) / "snapshots.sqlite3")
        self.workbook_path = Path(self.temp_dir.name) / "plan.xlsx"
        self._write_workbook(self.workbook_path)

    def tearDown(self):
        self.store.close()
        self.temp_dir.cleanup()

    def _write_workbook(self, path: Path):
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.title = "bp 26"
        worksheet["A1"] = "BUSINESS PLAN"
        worksheet["A2"] = "Crop"
        worksheet["B2"] = "Income"
        worksheet["A3"] = "Rapeseed"
        worksheet["B3"] = 10992000
        worksheet["B3"].number_format = "#,##0"
        worksheet["A4"] = SUMMARY_END_MARKER
        worksheet["B4"] = 7630320.889
        worksheet["B4"].number_format = "#,##0.0"
        workbook.save(path)

    def test_healthz_and_status(self):
        client = _MockBridgeClient(
            responses={
                "qgis_session_status": {
                    "bridge_status": "listening",
                    "session_id": "sid",
                    "qgis_version": "3.20.1",
                    "project_name": "demo",
                    "project_path": "C:\\demo.qgz",
                    "plugin_version": "0.1.0",
                }
            }
        )
        app = create_app(client=client, snapshot_store=self.store)
        http = TestClient(app)

        self.assertEqual(http.get("/healthz").status_code, 200)
        status = http.get("/api/status")
        self.assertEqual(status.status_code, 200)
        payload = status.json()
        self.assertEqual(payload["qgis"]["project_name"], "demo")
        self.assertEqual(payload["server"]["host"], "127.0.0.1")
        self.assertEqual(payload["server"]["port"], 8765)
        self.assertFalse(payload["qgis"]["cached_snapshot_available"])

    def test_bootstrap_proxy_and_snapshot_store(self):
        png_bytes = b"\x89PNG\r\n\x1a\npreview"
        bridge = _MockBridgeClient(
            responses={
                "qgis_preview_bootstrap": {
                    "project": {"name": "demo", "path": "C:\\demo.qgz"},
                    "view": {
                        "crs_authid": "EPSG:3857",
                        "proj4": "+proj=merc +a=6378137 +b=6378137 +units=m +no_defs",
                        "extent": [0.0, 0.0, 10.0, 10.0],
                        "center": [5.0, 5.0],
                        "scale": 5000.0,
                        "rotation": 0.0,
                        "canvas_size": [640, 480],
                    },
                    "layers": [
                        {"id": "layer-1", "name": "parcels", "geometry_type": "Polygon", "visible": True, "inspectable": True}
                    ],
                    "refresh_defaults": {"dpi": 96},
                },
                "qgis_preview_snapshot": {
                    "view": {
                        "crs_authid": "EPSG:3857",
                        "proj4": "+proj=merc +a=6378137 +b=6378137 +units=m +no_defs",
                        "extent": [0.0, 0.0, 10.0, 10.0],
                        "center": [5.0, 5.0],
                        "size": [640, 480],
                        "dpi": 96,
                    },
                    "png_base64": base64.b64encode(png_bytes).decode("ascii"),
                    "feature_layers": [
                        {
                            "layer_id": "layer-1",
                            "layer_name": "parcels",
                            "geometry_type": "Polygon",
                            "geojson_crs_authid": "EPSG:4326",
                            "geojson": {"type": "FeatureCollection", "features": []},
                        }
                    ],
                    "warnings": [],
                },
            }
        )
        app = create_app(client=bridge, snapshot_store=self.store)
        http = TestClient(app)

        bootstrap = http.get("/api/bootstrap")
        self.assertEqual(bootstrap.status_code, 200)
        self.assertEqual(bootstrap.json()["project"]["name"], "demo")
        self.assertEqual(bootstrap.json()["source"], "live")

        snapshot = http.post(
            "/api/snapshot",
            json={
                "view": {
                    "crs_authid": "EPSG:3857",
                    "extent": [0.0, 0.0, 10.0, 10.0],
                    "size": [640, 480],
                    "dpi": 96,
                },
                "visible_layer_ids": ["layer-1"],
                "inspectable_layer_ids": ["layer-1"],
            },
        )
        self.assertEqual(snapshot.status_code, 200)
        payload = snapshot.json()
        self.assertEqual(payload["source"], "live")
        self.assertIn("snapshot_id", payload)
        self.assertIsNotNone(self.store.get_latest_qgis_bootstrap())
        self.assertIsNotNone(self.store.get_latest_qgis_snapshot())

        image_response = http.get(payload["map_image_url"])
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(image_response.headers["content-type"], "image/png")
        self.assertEqual(image_response.content, png_bytes)

    def test_fallback_uses_latest_db_snapshots_for_qgis_and_excel(self):
        png_bytes = b"\x89PNG\r\n\x1a\npreview"
        live_bridge = _MockBridgeClient(
            responses={
                "qgis_preview_bootstrap": {
                    "project": {"name": "demo", "path": "C:\\demo.qgz"},
                    "view": {
                        "crs_authid": "EPSG:3857",
                        "proj4": "+proj=merc +a=6378137 +b=6378137 +units=m +no_defs",
                        "extent": [0.0, 0.0, 10.0, 10.0],
                        "center": [5.0, 5.0],
                        "scale": 5000.0,
                        "rotation": 0.0,
                        "canvas_size": [640, 480],
                    },
                    "layers": [
                        {"id": "layer-1", "name": "parcels", "geometry_type": "Polygon", "visible": True, "inspectable": True}
                    ],
                    "refresh_defaults": {"dpi": 96},
                },
                "qgis_preview_snapshot": {
                    "view": {
                        "crs_authid": "EPSG:3857",
                        "proj4": "+proj=merc +a=6378137 +b=6378137 +units=m +no_defs",
                        "extent": [0.0, 0.0, 10.0, 10.0],
                        "center": [5.0, 5.0],
                        "size": [640, 480],
                        "dpi": 96,
                    },
                    "png_base64": base64.b64encode(png_bytes).decode("ascii"),
                    "feature_layers": [],
                    "warnings": [],
                },
            }
        )
        live_app = create_app(
            client=live_bridge,
            snapshot_store=self.store,
            business_plan_service=BusinessPlanService(file_path=self.workbook_path),
        )
        live_http = TestClient(live_app)

        live_plan = live_http.get("/api/business-plan")
        self.assertEqual(live_plan.status_code, 200)
        self.assertEqual(live_plan.json()["source"], "live")

        live_bootstrap = live_http.get("/api/bootstrap")
        self.assertEqual(live_bootstrap.status_code, 200)
        self.assertEqual(live_bootstrap.json()["source"], "live")

        live_snapshot = live_http.post(
            "/api/snapshot",
            json={
                "view": {
                    "crs_authid": "EPSG:3857",
                    "extent": [0.0, 0.0, 10.0, 10.0],
                    "size": [640, 480],
                    "dpi": 96,
                },
                "visible_layer_ids": ["layer-1"],
                "inspectable_layer_ids": ["layer-1"],
            },
        )
        self.assertEqual(live_snapshot.status_code, 200)
        self.assertEqual(live_snapshot.json()["source"], "live")

        offline_bridge = _MockBridgeClient(
            errors={
                "qgis_preview_bootstrap": QgisBridgeError("bridge_down", "bridge failed"),
                "qgis_preview_snapshot": QgisBridgeError("bridge_down", "bridge failed"),
                "qgis_session_status": QgisBridgeError("bridge_down", "bridge failed"),
            }
        )
        offline_app = create_app(
            client=offline_bridge,
            snapshot_store=self.store,
            business_plan_service=BusinessPlanService(file_path=Path(self.temp_dir.name) / "missing.xlsx"),
        )
        offline_http = TestClient(offline_app)

        business_plan = offline_http.get("/api/business-plan")
        self.assertEqual(business_plan.status_code, 200)
        business_plan_payload = business_plan.json()
        self.assertTrue(business_plan_payload["available"])
        self.assertEqual(business_plan_payload["source"], "snapshot")
        self.assertIn("does not exist", business_plan_payload["live_error"])

        bootstrap = offline_http.get("/api/bootstrap")
        self.assertEqual(bootstrap.status_code, 200)
        bootstrap_payload = bootstrap.json()
        self.assertEqual(bootstrap_payload["source"], "snapshot")
        self.assertEqual(bootstrap_payload["project"]["name"], "demo")

        snapshot = offline_http.post(
            "/api/snapshot",
            json={
                "view": {
                    "crs_authid": "EPSG:3857",
                    "extent": [0.0, 0.0, 10.0, 10.0],
                    "size": [640, 480],
                    "dpi": 96,
                },
                "visible_layer_ids": ["layer-1"],
                "inspectable_layer_ids": ["layer-1"],
            },
        )
        self.assertEqual(snapshot.status_code, 200)
        snapshot_payload = snapshot.json()
        self.assertEqual(snapshot_payload["source"], "snapshot")
        self.assertTrue(snapshot_payload["warnings"])

        image_response = offline_http.get(snapshot_payload["map_image_url"])
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(image_response.content, png_bytes)

    def test_snapshot_validation_and_missing_cache_errors(self):
        app = create_app(client=_MockBridgeClient(responses={}), snapshot_store=self.store)
        http = TestClient(app)
        invalid = http.post(
            "/api/snapshot",
            json={
                "view": {"crs_authid": "EPSG:3857", "extent": [0, 0, 10], "size": [640, 480], "dpi": 96},
                "visible_layer_ids": ["layer-1"],
                "inspectable_layer_ids": ["layer-1"],
            },
        )
        self.assertEqual(invalid.status_code, 422)

        error_client = _MockBridgeClient(errors={"qgis_preview_bootstrap": QgisBridgeError("boom", "bridge failed")})
        error_app = create_app(client=error_client, snapshot_store=self.store)
        error_http = TestClient(error_app)
        failure = error_http.get("/api/bootstrap")
        self.assertEqual(failure.status_code, 502)

    def test_status_reports_disconnected_bridge_and_cache_availability(self):
        self.store.save_business_plan({"available": True, "file_name": "plan.xlsx", "rows": [], "columns": []})
        self.store.save_qgis_snapshot(
            request_payload={"view": {}, "visible_layer_ids": [], "inspectable_layer_ids": []},
            payload={"view": {"crs_authid": "EPSG:3857", "extent": [0, 0, 1, 1], "size": [1, 1], "dpi": 96}},
            png_bytes=b"png",
        )

        bridge = _MockBridgeClient(errors={"qgis_session_status": QgisBridgeError("boom", "bridge failed")})
        app = create_app(client=bridge, snapshot_store=self.store)
        http = TestClient(app)

        status = http.get("/api/status")
        self.assertEqual(status.status_code, 200)
        payload = status.json()
        self.assertFalse(payload["qgis"]["connected"])
        self.assertIn("bridge failed", payload["qgis"]["error"])
        self.assertTrue(payload["qgis"]["cached_snapshot_available"])
        self.assertTrue(payload["business_plan"]["cached_snapshot_available"])

    def test_missing_snapshot_returns_404(self):
        app = create_app(client=_MockBridgeClient(responses={}), snapshot_store=self.store)
        http = TestClient(app)
        missing = http.get("/api/snapshots/missing/map.png")
        self.assertEqual(missing.status_code, 404)

    def test_index_and_static_assets_disable_caching(self):
        app = create_app(client=_MockBridgeClient(responses={}), snapshot_store=self.store)
        http = TestClient(app)

        index = http.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertIn("no-store", index.headers.get("cache-control", ""))

        script = http.get("/static/app.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn("no-store", script.headers.get("cache-control", ""))
        self.assertEqual(script.headers.get("content-type"), "application/javascript; charset=utf-8")
        self.assertIn("Немає даних", script.text)


if __name__ == "__main__":
    unittest.main()
