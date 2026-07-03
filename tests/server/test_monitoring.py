import hashlib
import json
import threading
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
import rasterio
import httpx
import fiona
from fastapi.testclient import TestClient
from rasterio.io import MemoryFile
from rasterio.transform import from_bounds
from shapely.geometry import Polygon, mapping
from shapely.geometry import shape as shapely_shape

from codex_qgis_mcp.monitoring.config import MonitoringSettings
from codex_qgis_mcp.monitoring.fields import FieldImportError
from codex_qgis_mcp.monitoring.forward import prepare_forward_farm, source_manifest
from codex_qgis_mcp.monitoring.pipeline import calculate_indices
from codex_qgis_mcp.monitoring.providers import (
    CdsePublicCogProvider, CdseStacProvider, MockSceneProvider, SceneDescriptor,
)
from codex_qgis_mcp.monitoring.service import MonitoringService
from codex_qgis_mcp.monitoring.scheduler import MonitoringScheduler
from codex_qgis_mcp.preview_app import create_app


class MonitoringTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="monitoring-test-")
        self.root = Path(self.temp_dir.name)
        self.settings = MonitoringSettings(runtime_root=self.root / "runtime", alert_threshold=0.05)
        self.service = MonitoringService(settings=self.settings)
        self.geojson_path = self.root / "fields.geojson"
        self.geojson_path.write_text(json.dumps({
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"name": "Поле 101"},
                    "geometry": {"type": "Polygon", "coordinates": [[[33.37, 50.83], [33.382, 50.83], [33.382, 50.838], [33.37, 50.838], [33.37, 50.83]]]},
                },
                {
                    "type": "Feature",
                    "properties": {"name": "Дублікат"},
                    "geometry": {"type": "Polygon", "coordinates": [[[33.37, 50.83], [33.382, 50.83], [33.382, 50.838], [33.37, 50.838], [33.37, 50.83]]]},
                },
            ],
        }, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self.temp_dir.cleanup()

    def _import_and_run(self):
        imported = self.service.import_fields(self.geojson_path, farm_name="Тестове господарство")
        job = self.service.run_job("mock", "2026-06-01", "2026-06-30", 80)
        return imported, job

    def test_field_import_preserves_source_and_is_stable(self):
        source_before = self.geojson_path.read_bytes()
        first = self.service.import_fields(self.geojson_path, farm_name="Тестове господарство")
        normalized_before = Path(first["normalized_copy"]).read_bytes()
        second = self.service.import_fields(self.geojson_path, farm_name="Тестове господарство")
        self.assertEqual(first["inserted_count"], 1)
        self.assertEqual(second["inserted_count"], 0)
        self.assertEqual(second["duplicate_count"], 1)
        self.assertEqual(second["duplicate_field_ids"], first["field_ids"])
        self.assertEqual(self.geojson_path.read_bytes(), source_before)
        self.assertEqual(Path(first["normalized_copy"]).read_bytes(), normalized_before)
        self.assertEqual(hashlib.sha256(source_before).hexdigest(), first["source_sha256"])

    def test_zip_shapefile_requires_sidecars(self):
        archive_path = self.root / "broken.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("field.shp", b"not-a-shapefile")
        with self.assertRaises(FieldImportError) as context:
            self.service.import_fields(archive_path)
        self.assertIn("sidecar", str(context.exception))

    def test_forward_full_farm_import_is_filtered_repaired_preserved_and_idempotent(self):
        source = self.root / "Forward fixture.shp"
        schema = {
            "geometry": "Polygon",
            "properties": {
                "id": "int",
                "Area": "float",
                "Field_Name": "str:20",
                "Area_dron": "float",
                "Culture23": "str:12",
                "Cult 2024": "str:15",
            },
        }
        with fiona.open(source, "w", driver="ESRI Shapefile", crs="EPSG:32636", schema=schema, encoding="UTF-8") as sink:
            sink.write({
                "geometry": mapping(Polygon([(608000, 5560000), (608100, 5560000), (608100, 5560100), (608000, 5560100), (608000, 5560000)])),
                "properties": {"id": 1, "Area": 1.0, "Field_Name": "СОВ№1", "Area_dron": 1.0, "Culture23": None, "Cult 2024": "Wheat"},
            })
            sink.write({
                "geometry": mapping(Polygon([(608200, 5560000), (608300, 5560100), (608200, 5560100), (608300, 5560000), (608200, 5560000)])),
                "properties": {"id": 2, "Area": 1.0, "Field_Name": None, "Area_dron": 1.0, "Culture23": "СОГ№2", "Cult 2024": "Soy"},
            })
            sink.write({
                "geometry": mapping(Polygon([(608400, 5560000), (608500, 5560000), (608500, 5560100), (608400, 5560100), (608400, 5560000)])),
                "properties": {"id": None, "Area": None, "Field_Name": None, "Area_dron": None, "Culture23": None, "Cult 2024": None},
            })

        before = source_manifest(source)
        first = prepare_forward_farm(self.service, source, farm_name="Forward")
        after = source_manifest(source)
        second = prepare_forward_farm(self.service, source, farm_name="Forward")

        self.assertEqual(before, after)
        self.assertEqual(first["report"]["source_feature_count"], 3)
        self.assertEqual(first["report"]["included_field_count"], 2)
        self.assertEqual(first["report"]["excluded_feature_count"], 1)
        self.assertEqual(first["report"]["invalid_identified_count"], 1)
        self.assertEqual(first["import"]["inserted_count"], 2)
        self.assertEqual(second["import"]["inserted_count"], 0)
        self.assertEqual(second["import"]["duplicate_count"], 2)
        fields = self.service.fields_geojson()["features"]
        self.assertEqual({item["properties"]["name"] for item in fields}, {"СОВ№1", "СОГ№2"})
        self.assertEqual(first["totals"]["field_count"], 2)

    def test_indices_match_explicit_formulas(self):
        shape = (2, 2)
        bands = {name: np.full(shape, value, dtype="float32") for name, value in {
            "B02": 0.1, "B03": 0.2, "B04": 0.2, "B05": 0.3, "B08": 0.6, "B8A": 0.55, "B11": 0.25
        }.items()}
        result = calculate_indices(bands)
        self.assertAlmostEqual(float(result["NDVI"][0, 0]), 0.5, places=6)
        self.assertAlmostEqual(float(result["NDRE"][0, 0]), (0.55 - 0.3) / (0.55 + 0.3), places=6)
        self.assertAlmostEqual(float(result["NDMI"][0, 0]), (0.6 - 0.25) / (0.6 + 0.25), places=6)
        self.assertAlmostEqual(float(result["NDWI"][0, 0]), (0.2 - 0.6) / (0.2 + 0.6), places=6)

    def test_multi_field_catalogue_search_uses_conservative_envelope(self):
        self.service.import_fields(self.geojson_path, farm_name="Тестове господарство")
        captured = {}

        class CaptureProvider:
            def search(self, aoi_geojson, start_date, end_date, max_cloud_cover):
                captured["aoi"] = aoi_geojson
                return []

        self.service._provider = lambda name: CaptureProvider()
        result = self.service.run_job("mock", "2026-06-01", "2026-06-30", 80)
        search_geometry = shapely_shape(captured["aoi"])
        field_geometry = shapely_shape(self.service.fields_geojson()["features"][0]["geometry"])
        self.assertTrue(search_geometry.equals(field_geometry.envelope))
        self.assertEqual(result["result"]["scene_count"], 0)

    def test_vertical_slice_cog_provenance_stats_alerts_and_idempotency(self):
        imported, first = self._import_and_run()
        counts_before = self.service.overview()["counts"]
        second = self.service.run_job("mock", "2026-06-01", "2026-06-30", 80)
        counts_after = self.service.overview()["counts"]
        self.assertEqual(first["state"], "completed")
        self.assertTrue(second["idempotent_reuse"])
        self.assertEqual(first["job_id"], second["job_id"])
        self.assertEqual(counts_before, counts_after)
        self.assertEqual(counts_before["assets"], 21)
        self.assertEqual(counts_before["field_stats"], 18)
        self.assertGreaterEqual(counts_before["alerts"], 1)

        asset = self.service.qgis_qa_manifest()["assets"][0]
        record = self.service.asset(asset["asset_id"])
        path = Path(record["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), record["sha256"])
        self.assertEqual(record["provenance"]["output_sha256"], record["sha256"])
        self.assertIn("invalid_scl_classes", record["provenance"])
        with rasterio.open(path) as dataset:
            self.assertIn(dataset.count, {1, 3})
            if dataset.count == 1:
                self.assertEqual(dataset.nodata, -9999.0)
            self.assertEqual(dataset.tags()["ALGORITHM_VERSION"], self.settings.algorithm_version)
            self.assertTrue(dataset.driver in {"GTiff", "COG"})

        field_id = imported["field_ids"][0]
        series = self.service.time_series(field_id, "NDVI")
        self.assertEqual(len(series), 3)
        self.assertTrue(all(point["valid_pixels"] > 0 for point in series))
        self.assertTrue(all(0 <= point["cloud_percent"] <= 100 for point in series))

    def test_failed_job_preserves_previous_success(self):
        self._import_and_run()
        counts_before = self.service.overview()["counts"].copy()

        class FailingProvider(MockSceneProvider):
            def load(self, descriptor, bounds_wgs84):
                raise RuntimeError("fixture failure")

        self.service._provider = lambda name: FailingProvider()
        with self.assertRaisesRegex(RuntimeError, "fixture failure"):
            self.service.run_job("mock", "2026-05-01", "2026-05-31", 80)
        counts_after = self.service.overview()["counts"]
        self.assertEqual(counts_before["assets"], counts_after["assets"])
        self.assertEqual(counts_before["field_stats"], counts_after["field_stats"])
        self.assertEqual(counts_after["jobs"], counts_before["jobs"] + 1)
        failed = self.service.database.fetchone("SELECT state,error FROM jobs ORDER BY requested_at DESC LIMIT 1")
        self.assertEqual(failed["state"], "failed")

    def test_http_vertical_slice(self):
        imported, job = self._import_and_run()
        app = create_app(monitoring_service=self.service)
        http = TestClient(app)
        self.assertEqual(http.get("/monitoring").status_code, 200)
        overview = http.get("/api/monitor/overview")
        self.assertEqual(overview.status_code, 200)
        self.assertIn("НЕ LIVE", overview.json()["data_status"])
        health = http.get("/api/monitor/health")
        self.assertEqual(health.status_code, 200)
        self.assertTrue(health.json()["ok"])
        fields = http.get("/api/monitor/fields")
        self.assertEqual(len(fields.json()["features"]), 1)
        series = http.get("/api/monitor/series/{0}?index=NDMI".format(imported["field_ids"][0]))
        self.assertEqual(len(series.json()["points"]), 3)
        self.assertEqual(http.get("/api/monitor/jobs/" + job["job_id"]).json()["state"], "completed")
        csv_response = http.get("/api/monitor/export/stats.csv")
        self.assertIn("field_id", csv_response.text)
        asset_id = self.service.qgis_qa_manifest()["assets"][0]["asset_id"]
        raster = http.get("/api/monitor/assets/" + asset_id)
        self.assertEqual(raster.status_code, 200)
        self.assertEqual(raster.headers["x-content-sha256"], self.service.asset(asset_id)["sha256"])
        preview_meta = http.get("/api/monitor/assets/" + asset_id + "/preview-meta")
        self.assertEqual(preview_meta.status_code, 200)
        self.assertEqual(len(preview_meta.json()["bounds_wgs84"]), 4)
        preview = http.get("/api/monitor/assets/" + asset_id + "/preview.png")
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.headers["content-type"], "image/png")
        self.assertTrue(preview.content.startswith(b"\x89PNG"))

    def test_cdse_process_provider_uses_oauth_cache_and_aligned_resampling_requests(self):
        requests = []

        def geotiff(payload, count, dtype):
            width, height = payload["output"]["width"], payload["output"]["height"]
            bbox = payload["input"]["bounds"]["bbox"]
            epsg = payload["input"]["bounds"]["properties"]["crs"].rsplit("/", 1)[1]
            profile = {
                "driver": "GTiff", "width": width, "height": height, "count": count,
                "dtype": dtype, "crs": "EPSG:" + epsg,
                "transform": from_bounds(*bbox, width=width, height=height),
            }
            data = np.full((count, height, width), 4 if dtype == "uint8" else 0.25, dtype=dtype)
            with MemoryFile() as memory:
                with memory.open(**profile) as dataset:
                    dataset.write(data)
                return memory.read()

        def handler(request):
            requests.append(request)
            if str(request.url).endswith("/token"):
                return httpx.Response(200, json={"access_token": "test-token", "expires_in": 3600})
            payload = json.loads(request.content)
            is_scl = "sample.SCL" in payload["evalscript"]
            return httpx.Response(200, content=geotiff(payload, 1 if is_scl else 7, "uint8" if is_scl else "float32"))

        provider = CdseStacProvider(
            "https://catalog.invalid", process_url="https://process.invalid/process",
            token_url="https://identity.invalid/token", client_id="client", client_secret="secret",
            transport=httpx.MockTransport(handler),
        )
        descriptor = SceneDescriptor(
            provider="cdse", external_id="S2_TEST", acquisition_time="2026-07-02T08:46:01Z",
            processing_baseline="05.12", cloud_cover_catalog=12.0,
            source_url="https://catalog.invalid/items/S2_TEST", metadata={"live": True},
        )
        first = provider.load(descriptor, (33.37, 50.83, 33.382, 50.838))
        second = provider.load(descriptor, (33.37, 50.83, 33.382, 50.838))
        self.assertEqual(first.scl.shape, first.bands["B02"].shape)
        self.assertEqual(second.crs, first.crs)
        self.assertEqual(sum(str(request.url).endswith("/token") for request in requests), 1)
        process_payloads = [json.loads(request.content) for request in requests if "process.invalid" in str(request.url)]
        self.assertEqual(len(process_payloads), 4)
        self.assertEqual(process_payloads[0]["input"]["data"][0]["processing"]["upsampling"], "BILINEAR")
        self.assertEqual(process_payloads[1]["input"]["data"][0]["processing"]["upsampling"], "NEAREST")
        self.assertTrue(process_payloads[0]["input"]["data"][0]["processing"]["harmonizeValues"])

    def test_cdse_public_cog_requires_exact_product_match_and_aligns_assets(self):
        provider = CdsePublicCogProvider(
            "https://catalog.invalid/v1",
            earth_search_url="https://earth.invalid/v1",
            allowed_asset_prefixes=(str(self.root),),
        )
        target_crs, bounds, target_width, target_height = provider._target_grid((33.37, 50.83, 33.382, 50.838))
        assets = {}
        for band_name, asset_key in provider.EARTH_ASSETS.items():
            gsd = 20 if band_name in {"B05", "B8A", "B11", "SCL"} else 10
            width = max(1, int(round((bounds[2] - bounds[0]) / gsd)))
            height = max(1, int(round((bounds[3] - bounds[1]) / gsd)))
            path = self.root / (band_name + ".tif")
            dtype = "uint8" if band_name == "SCL" else "uint16"
            value = 4 if band_name == "SCL" else 3000
            with rasterio.open(
                path, "w", driver="GTiff", width=width, height=height, count=1, dtype=dtype,
                crs=target_crs, transform=from_bounds(*bounds, width=width, height=height), nodata=0,
            ) as dataset:
                dataset.write(np.full((height, width), value, dtype=dtype), 1)
            raster_band = {"nodata": 0, "spatial_resolution": gsd}
            if band_name != "SCL":
                raster_band.update({"scale": 0.0001, "offset": -0.1})
            assets[asset_key] = {
                "href": str(path), "gsd": gsd, "raster:bands": [raster_band],
            }

        cdse_id = "S2C_MSIL2A_20260702T084601_N0512_R107_T36UXA_20260702T140813"
        cdse_feature = {
            "id": cdse_id, "collection": "sentinel-2-l2a",
            "properties": {"datetime": "2026-07-02T08:46:01Z", "processing:version": "05.12", "eo:cloud_cover": 9.5},
            "links": [{"rel": "self", "href": "https://catalog.invalid/items/" + cdse_id}],
        }
        earth_feature = {
            "id": "S2C_36UXA_20260702_0_L2A",
            "properties": {"s2:product_uri": cdse_id + ".SAFE", "eo:cloud_cover": 9.5},
            "links": [{"rel": "self", "href": "https://earth.invalid/items/exact"}],
            "assets": assets,
        }

        def handler(request):
            if request.url.host == "catalog.invalid":
                return httpx.Response(200, json={"features": [cdse_feature]})
            return httpx.Response(200, json={"features": [earth_feature]})

        provider.transport = httpx.MockTransport(handler)
        scenes = provider.search(
            {"type": "Point", "coordinates": [33.376, 50.834]}, "2026-07-01", "2026-07-03", 70
        )
        self.assertEqual(len(scenes), 1)
        self.assertEqual(scenes[0].provider, "cdse_cog")
        self.assertEqual(provider.search_report["public_cog_match_count"], 1)
        raster = provider.load(scenes[0], (33.37, 50.83, 33.382, 50.838))
        self.assertEqual(raster.scl.shape, (target_height, target_width))
        self.assertEqual(raster.bands["B11"].shape, raster.scl.shape)
        self.assertAlmostEqual(float(np.nanmedian(raster.bands["B02"])), 0.2, places=5)
        self.assertTrue(np.all(raster.scl == 4))

    def test_cdse_public_cog_mosaics_adjacent_tiles_per_acquisition(self):
        provider = CdsePublicCogProvider("https://catalog.invalid/v1")
        acquired = "2026-07-02T08:46:01Z"
        first = SceneDescriptor(
            provider="cdse_cog", external_id="S2C_TILE_36UWA", acquisition_time=acquired,
            processing_baseline="05.12", cloud_cover_catalog=9.0,
            source_url="https://catalog.invalid/items/36UWA",
            metadata={"asset_provenance": {"B02": {"href": "one"}}, "cdse_stac": {"id": "36UWA"}},
        )
        second = SceneDescriptor(
            provider="cdse_cog", external_id="S2C_TILE_36UXA", acquisition_time=acquired,
            processing_baseline="05.12", cloud_cover_catalog=12.0,
            source_url="https://catalog.invalid/items/36UXA",
            metadata={"asset_provenance": {"B02": {"href": "two"}}, "cdse_stac": {"id": "36UXA"}},
        )
        mosaics = provider._mosaic_scenes([second, first])
        self.assertEqual(len(mosaics), 1)
        self.assertTrue(mosaics[0].external_id.startswith("S2_MOSAIC_20260702084601_"))
        self.assertEqual(mosaics[0].cloud_cover_catalog, 12.0)
        self.assertEqual(mosaics[0].metadata["cdse_product_ids"], ["S2C_TILE_36UWA", "S2C_TILE_36UXA"])
        self.assertEqual(len(mosaics[0].metadata["mosaic_tiles"]), 2)
        provenance = self.service.pipeline._provenance(
            {"geometry_sha256": "field-geometry"}, mosaics[0], "NDVI", "output-hash", "formula"
        )
        self.assertEqual(len(provenance["catalogue_sources"]["mosaic_tiles"]), 2)
        self.assertEqual(set(provenance["source_assets"]), {"S2C_TILE_36UWA", "S2C_TILE_36UXA"})

    def test_hosting_basic_auth_protects_dashboard_but_not_healthcheck(self):
        self._import_and_run()
        with patch.dict("os.environ", {
            "QGIS_MONITOR_WEB_USER": "agro", "QGIS_MONITOR_WEB_PASSWORD": "correct-horse-battery-staple",
        }):
            http = TestClient(create_app(monitoring_service=self.service))
            self.assertEqual(http.get("/healthz").status_code, 200)
            denied = http.get("/monitoring")
            self.assertEqual(denied.status_code, 401)
            self.assertIn("Basic", denied.headers["www-authenticate"])
            self.assertEqual(
                http.get("/monitoring", auth=("agro", "correct-horse-battery-staple")).status_code,
                200,
            )

    def test_http_upload_limit_is_enforced_before_gis_import(self):
        settings = MonitoringSettings(runtime_root=self.root / "small-upload", max_upload_bytes=8)
        http = TestClient(create_app(monitoring_service=MonitoringService(settings=settings)))
        response = http.post(
            "/api/monitor/fields/import",
            files={"file": ("oversize.geojson", b"123456789", "application/geo+json")},
            data={"farm_name": "Тест"},
        )
        self.assertEqual(response.status_code, 413)
        self.assertEqual(list(settings.staging_dir.iterdir()), [])

    def test_in_process_scheduler_runs_and_stops_cleanly(self):
        completed = threading.Event()

        class FakeService:
            def run_job(self):
                completed.set()
                return {"job_id": "scheduled-job", "state": "completed"}

        scheduler = MonitoringScheduler(FakeService(), interval_seconds=300, initial_delay_seconds=0)
        scheduler.start()
        self.assertTrue(completed.wait(2))
        self.assertTrue(scheduler.wait_for_run(2))
        status = scheduler.status()
        self.assertEqual(status["last_job_id"], "scheduled-job")
        self.assertEqual(status["last_state"], "completed")
        self.assertTrue(status["thread_alive"])
        scheduler.stop()
        self.assertFalse(scheduler.status()["thread_alive"])


if __name__ == "__main__":
    unittest.main()
