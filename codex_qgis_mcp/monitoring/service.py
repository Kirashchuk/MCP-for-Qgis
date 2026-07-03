import csv
import hashlib
import io
import json
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import Resampling
from rasterio.warp import transform_bounds
from shapely.geometry import mapping, shape
from shapely.ops import unary_union

from .config import MonitoringSettings
from .database import MonitoringDatabase, utc_now
from .fields import FieldImporter
from .pipeline import EoPipeline
from .providers import CdsePublicCogProvider, CdseStacProvider, MockSceneProvider


class MonitoringService:
    def __init__(self, settings=None):
        self.settings = settings or MonitoringSettings.from_env()
        self.settings.ensure_directories()
        self.database = MonitoringDatabase(self.settings.database_path)
        self.importer = FieldImporter(self.database, self.settings)
        self.pipeline = EoPipeline(self.database, self.settings)
        self._job_lock = threading.Lock()

    def import_fields(self, path, farm_name="Демо-господарство", source_name=None):
        return self.importer.import_file(path, farm_name=farm_name, original_name=source_name)

    def run_job(self, provider=None, start_date=None, end_date=None, max_cloud_cover=80.0):
        provider_name = (provider or self.settings.provider).lower()
        end_date = end_date or date.today().isoformat()
        start_date = start_date or (date.fromisoformat(end_date) - timedelta(days=30)).isoformat()
        if date.fromisoformat(start_date) > date.fromisoformat(end_date):
            raise ValueError("start_date must not be after end_date")
        if not 0 <= float(max_cloud_cover) <= 100:
            raise ValueError("max_cloud_cover must be between 0 and 100")
        fields = self.database.fetchall("SELECT * FROM fields ORDER BY field_id")
        if not fields:
            raise ValueError("Спочатку імпортуйте межі полів.")
        key_payload = {
            "provider": provider_name, "start_date": start_date, "end_date": end_date,
            "max_cloud_cover": float(max_cloud_cover), "algorithm_version": self.settings.algorithm_version,
            "fields": [(field["field_id"], field["geometry_sha256"]) for field in fields],
        }
        job_key = hashlib.sha256(json.dumps(key_payload, sort_keys=True).encode("utf-8")).hexdigest()
        existing = self.database.fetchone("SELECT * FROM jobs WHERE job_key=?", (job_key,))
        if self._job_reusable(existing, len(fields)):
            return self._job_payload(existing) | {"idempotent_reuse": True}

        with self._job_lock:
            existing = self.database.fetchone("SELECT * FROM jobs WHERE job_key=?", (job_key,))
            if self._job_reusable(existing, len(fields)):
                return self._job_payload(existing) | {"idempotent_reuse": True}
            job_id = existing["job_id"] if existing else uuid.uuid4().hex
            locked_result = None
            with self.database.transaction() as connection:
                current_row = connection.execute("SELECT * FROM jobs WHERE job_key=?", (job_key,)).fetchone()
                current = dict(current_row) if current_row else None
                if current and current["state"] == "running":
                    locked_result = self._job_payload(current) | {"already_running": True, "idempotent_reuse": False}
                elif current and existing is None and current["state"] == "completed" and not provider_name.startswith("cdse"):
                    locked_result = self._job_payload(current) | {"idempotent_reuse": True}
                elif current:
                    job_id = current["job_id"]
                    connection.execute(
                        "UPDATE jobs SET state='running',started_at=?,completed_at=NULL,error=NULL,result_json=NULL WHERE job_id=?",
                        (utc_now(), job_id),
                    )
                else:
                    connection.execute(
                        "INSERT INTO jobs(job_id,job_key,provider,state,parameters_json,requested_at,started_at) VALUES(?,?,?,?,?,?,?)",
                        (job_id, job_key, provider_name, "running", json.dumps(key_payload), utc_now(), utc_now()),
                    )
            if locked_result is not None:
                return locked_result
            try:
                provider_instance = self._provider(provider_name)
                aoi = unary_union([shape(json.loads(field["geometry_json"])) for field in fields])
                # Detailed multi-field boundaries can exceed catalogue/WAF request limits.
                # The envelope is a conservative search geometry: it may return extra scenes,
                # but it cannot omit a scene intersecting any field. Pixel clipping still uses
                # the exact stored field geometries below.
                scenes = provider_instance.search(mapping(aoi.envelope), start_date, end_date, float(max_cloud_cover))
                scene_results = []
                for descriptor in scenes:
                    self._upsert_scene(job_id, descriptor)
                    existing_assets = self.database.fetchone(
                        "SELECT COUNT(*) AS count FROM assets WHERE scene_id=? AND algorithm_version=?",
                        (descriptor.scene_id, self.settings.algorithm_version),
                    )["count"]
                    existing_stats = self.database.fetchone(
                        "SELECT COUNT(*) AS count FROM field_stats WHERE scene_id=? AND algorithm_version=?",
                        (descriptor.scene_id, self.settings.algorithm_version),
                    )["count"]
                    expected_assets = len(fields) * 7
                    expected_stats = len(fields) * 6
                    if existing_assets >= expected_assets and existing_stats >= expected_stats:
                        refreshed = self.pipeline.refresh_provenance(descriptor, fields)
                        self._set_job_scene(job_id, descriptor.scene_id, "reused")
                        scene_results.append({
                            "scene_id": descriptor.scene_id, "state": "reused",
                            "asset_count": existing_assets, "provenance_refreshed": refreshed,
                        })
                        continue
                    raster = provider_instance.load(descriptor, aoi.bounds)
                    result = self.pipeline.process_scene(raster, fields, job_id)
                    self._set_job_scene(job_id, descriptor.scene_id, "processed")
                    scene_results.append({"scene_id": descriptor.scene_id, "state": "processed", **result})
                self._rebuild_alerts()
                result = {
                    "scene_count": len(scenes), "scenes": scene_results,
                    "live_catalogue": provider_name.startswith("cdse"),
                    "live_processing": provider_name.startswith("cdse") and any(
                        item["state"] in {"processed", "reused"} for item in scene_results
                    ),
                    "skip_policy": "Scenes above max_cloud_cover={0}% are excluded by provider search; empty results are recorded, never interpolated.".format(max_cloud_cover),
                    "provider_note": (
                        "Offline deterministic fixture; not live satellite data."
                        if provider_name == "mock"
                        else (
                            "Live official CDSE STAC discovery with exact-product public AWS Sentinel-2 COG pixels."
                            if provider_name == "cdse_cog"
                            else "Live CDSE STAC discovery and authenticated Sentinel Hub Process API raster processing."
                        )
                    ),
                    "provider_search_report": getattr(provider_instance, "search_report", None),
                }
                with self.database.transaction() as connection:
                    connection.execute(
                        "UPDATE jobs SET state='completed',completed_at=?,result_json=? WHERE job_id=?",
                        (utc_now(), json.dumps(result, ensure_ascii=False), job_id),
                    )
                    connection.execute(
                        "INSERT INTO audit_log(occurred_at,actor,action,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                        (utc_now(), "scheduler", "monitoring.job.completed", "job", job_id, json.dumps(result, ensure_ascii=False)),
                    )
                return self.get_job(job_id) | {"idempotent_reuse": False}
            except Exception as exc:
                with self.database.transaction() as connection:
                    connection.execute(
                        "UPDATE jobs SET state='failed',completed_at=?,error=? WHERE job_id=?",
                        (utc_now(), str(exc), job_id),
                    )
                    connection.execute(
                        "INSERT INTO audit_log(occurred_at,actor,action,entity_type,entity_id,details_json) VALUES(?,?,?,?,?,?)",
                        (utc_now(), "scheduler", "monitoring.job.failed", "job", job_id, json.dumps({"error": str(exc)})),
                    )
                raise

    def get_job(self, job_id):
        row = self.database.fetchone("SELECT * FROM jobs WHERE job_id=?", (job_id,))
        if not row:
            return None
        payload = self._job_payload(row)
        payload["scenes"] = self.database.fetchall(
            "SELECT js.scene_id,js.state,js.error,s.external_id,s.acquisition_time,s.source_url "
            "FROM job_scenes js JOIN scenes s ON s.scene_id=js.scene_id WHERE js.job_id=? ORDER BY s.acquisition_time",
            (job_id,),
        )
        return payload

    def overview(self):
        counts = {}
        for table in ("fields", "scenes", "assets", "field_stats", "alerts", "jobs"):
            if table in {"assets", "field_stats"}:
                counts[table] = self.database.fetchone(
                    "SELECT COUNT(*) AS count FROM " + table + " WHERE algorithm_version=?",
                    (self.settings.algorithm_version,),
                )["count"]
            else:
                counts[table] = self.database.fetchone("SELECT COUNT(*) AS count FROM " + table)["count"]
        latest = self.database.fetchone(
            "SELECT acquisition_time,source_url,provider,external_id FROM scenes ORDER BY acquisition_time DESC LIMIT 1"
        )
        if latest and latest["provider"] != "mock":
            acquired = datetime.fromisoformat(latest["acquisition_time"].replace("Z", "+00:00"))
            latency_hours = max(0.0, (datetime.now(timezone.utc) - acquired).total_seconds() / 3600.0)
            latency_reason = None
        else:
            latency_hours = None
            latency_reason = "Mock acquisition time is fixture metadata; operational latency is not claimed."
        jobs = self.database.fetchall("SELECT * FROM jobs ORDER BY requested_at DESC LIMIT 10")
        return {
            "mode": self.settings.provider,
            "data_status": (
                "OFFLINE MOCK — НЕ LIVE" if self.settings.provider == "mock"
                else "LIVE CDSE + PUBLIC SENTINEL-2 COG" if self.settings.provider == "cdse_cog"
                else "CDSE LIVE CATALOGUE"
            ),
            "algorithm_version": self.settings.algorithm_version,
            "alert_rule": {
                "type": "absolute deviation from historical median",
                "threshold": self.settings.alert_threshold,
                "minimum_history": self.settings.alert_min_history,
            },
            "counts": counts,
            "latest_acquisition": latest,
            "latency_hours": latency_hours,
            "latency_reason": latency_reason,
            "jobs": [self._job_payload(job) for job in jobs],
            "disclaimer": "Індекси є сигналами для огляду, а не агрономічним діагнозом.",
        }

    def health(self):
        database_ok = self.database.fetchone("SELECT 1 AS ok")["ok"] == 1
        probe = self.settings.runtime_root / ".healthcheck"
        try:
            probe.write_text("ok", encoding="ascii")
            probe.unlink()
            storage_ok = True
        except OSError:
            storage_ok = False
        return {
            "ok": bool(database_ok and storage_ok),
            "database": "ok" if database_ok else "error",
            "storage": "ok" if storage_ok else "error",
            "provider_mode": self.settings.provider,
            "live_raster_processing": bool(
                self.settings.provider == "cdse_cog" or (
                    self.settings.provider == "cdse"
                    and (self.settings.cdse_access_token or (
                        self.settings.cdse_client_id and self.settings.cdse_client_secret
                    ))
                )
            ),
        }

    def fields_geojson(self):
        rows = self.database.fetchall("SELECT * FROM fields ORDER BY name")
        return {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature", "id": row["field_id"], "geometry": json.loads(row["geometry_json"]),
                "properties": {"field_id": row["field_id"], "name": row["name"], "area_ha": row["area_ha"]},
            } for row in rows],
        }

    def time_series(self, field_id, index_name="NDVI"):
        if index_name.upper() == "TRUE_COLOR":
            return self.database.fetchall(
                "SELECT a.field_id,a.scene_id,a.index_name,a.asset_id,NULL AS mean,NULL AS median,NULL AS minimum,"
                "NULL AS maximum,NULL AS p10,NULL AS p90,NULL AS std,NULL AS valid_pixels,NULL AS total_pixels,"
                "NULL AS valid_percent,NULL AS cloud_percent,s.acquisition_time,s.processing_baseline,s.source_url,"
                "s.provider,s.external_id FROM assets a JOIN scenes s ON s.scene_id=a.scene_id "
                "WHERE a.field_id=? AND a.index_name='TRUE_COLOR' AND a.algorithm_version=? ORDER BY s.acquisition_time",
                (field_id, self.settings.algorithm_version),
            )
        return self.database.fetchall(
            "SELECT fs.*,s.acquisition_time,s.processing_baseline,s.source_url,s.provider,s.external_id,a.asset_id "
            "FROM field_stats fs JOIN scenes s ON s.scene_id=fs.scene_id "
            "LEFT JOIN assets a ON a.field_id=fs.field_id AND a.scene_id=fs.scene_id AND a.index_name=fs.index_name "
            "AND a.algorithm_version=fs.algorithm_version WHERE fs.field_id=? AND fs.index_name=? "
            "AND fs.algorithm_version=? ORDER BY s.acquisition_time",
            (field_id, index_name.upper(), self.settings.algorithm_version),
        )

    def alerts(self):
        return self.database.fetchall(
            "SELECT a.*,f.name AS field_name,s.acquisition_time FROM alerts a "
            "JOIN fields f ON f.field_id=a.field_id JOIN scenes s ON s.scene_id=a.scene_id "
            "ORDER BY s.acquisition_time DESC"
        )

    def csv_export(self):
        rows = self.database.fetchall(
            "SELECT f.field_id,f.name AS field_name,s.acquisition_time,s.external_id,s.provider,s.processing_baseline,"
            "fs.index_name,fs.mean,fs.median,fs.minimum,fs.maximum,fs.p10,fs.p90,fs.std,fs.valid_pixels,"
            "fs.total_pixels,fs.valid_percent,fs.cloud_percent,s.source_url FROM field_stats fs "
            "JOIN fields f ON f.field_id=fs.field_id JOIN scenes s ON s.scene_id=fs.scene_id "
            "ORDER BY f.name,s.acquisition_time,fs.index_name"
        )
        output = io.StringIO()
        if rows:
            writer = csv.DictWriter(output, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        return output.getvalue()

    def asset(self, asset_id):
        row = self.database.fetchone("SELECT * FROM assets WHERE asset_id=?", (asset_id,))
        if not row:
            return None
        path = Path(row["path"]).resolve()
        if self.settings.assets_dir.resolve() not in path.parents:
            raise RuntimeError("Asset path escaped the configured COG root.")
        row["path"] = str(path)
        row["provenance"] = json.loads(row.pop("provenance_json"))
        return row

    def asset_preview(self, asset_id, max_size=1200):
        asset = self.asset(asset_id)
        if asset is None:
            return None
        max_size = min(max(int(max_size), 64), 2048)
        with rasterio.open(asset["path"]) as dataset:
            scale = min(1.0, max_size / max(dataset.width, dataset.height))
            width = max(1, int(round(dataset.width * scale)))
            height = max(1, int(round(dataset.height * scale)))
            if dataset.count >= 3:
                rgb = dataset.read(
                    indexes=[1, 2, 3], out_shape=(3, height, width), resampling=Resampling.bilinear
                ).transpose(1, 2, 0).astype("uint8")
                alpha = dataset.dataset_mask(out_shape=(height, width), resampling=Resampling.nearest)
                rgba = np.dstack([rgb, alpha.astype("uint8")])
            else:
                values = dataset.read(
                    1, out_shape=(height, width), masked=True, resampling=Resampling.bilinear
                )
                normalized = np.clip((values.filled(-1.0) + 1.0) / 2.0, 0.0, 1.0)
                rgba = self._index_rgba(normalized, ~np.ma.getmaskarray(values))
            bounds = transform_bounds(dataset.crs, "EPSG:4326", *dataset.bounds, densify_pts=21)
        output = io.BytesIO()
        Image.fromarray(rgba, mode="RGBA").save(output, format="PNG", optimize=True)
        return {
            "png": output.getvalue(),
            "bounds_wgs84": [float(value) for value in bounds],
            "width": width,
            "height": height,
            "asset": {key: asset[key] for key in (
                "asset_id", "field_id", "scene_id", "index_name", "sha256", "algorithm_version"
            )},
        }

    def _index_rgba(self, normalized, valid):
        low = np.array([166, 46, 50], dtype="float32")
        middle = np.array([242, 205, 93], dtype="float32")
        high = np.array([38, 133, 79], dtype="float32")
        first = np.minimum(normalized * 2.0, 1.0)[..., None]
        second = np.maximum((normalized - 0.5) * 2.0, 0.0)[..., None]
        rgb = low + (middle - low) * first + (high - middle) * second
        alpha = np.where(valid, 230, 0).astype("uint8")[..., None]
        return np.concatenate([np.rint(rgb).astype("uint8"), alpha], axis=2)

    def qgis_qa_manifest(self, limit=100):
        rows = self.database.fetchall(
            "SELECT a.asset_id,a.path,a.index_name,a.field_id,a.scene_id,a.sha256,s.acquisition_time "
            "FROM assets a JOIN scenes s ON s.scene_id=a.scene_id WHERE a.algorithm_version=? "
            "ORDER BY s.acquisition_time DESC LIMIT ?",
            (self.settings.algorithm_version, min(max(int(limit), 1), 500)),
        )
        return {
            "purpose": "Typed read-only manifest for QGIS QA/visualisation; no raster processing in QGIS GUI.",
            "generated_at": utc_now(), "assets": rows,
        }

    def _provider(self, name):
        if name == "mock":
            return MockSceneProvider()
        if name == "cdse":
            return CdseStacProvider(
                self.settings.cdse_stac_url,
                process_url=self.settings.cdse_process_url,
                token_url=self.settings.cdse_token_url,
                client_id=self.settings.cdse_client_id,
                client_secret=self.settings.cdse_client_secret,
                access_token=self.settings.cdse_access_token,
            )
        if name == "cdse_cog":
            return CdsePublicCogProvider(
                self.settings.cdse_stac_url,
                earth_search_url=self.settings.earth_search_url,
            )
        raise ValueError("Unknown provider: " + name)

    def _job_reusable(self, row, field_count):
        if not row or row["state"] != "completed" or not row.get("result_json"):
            return False
        if str(row.get("provider") or "").startswith("cdse"):
            # Re-query during the same UTC day so a newly published scene is not hidden by the job key.
            # Scene/asset idempotency below still prevents duplicate processing.
            return False
        result = json.loads(row["result_json"])
        scene_count = int(result.get("scene_count", 0))
        if scene_count == 0:
            return True
        assets = self.database.fetchone(
            "SELECT COUNT(*) AS count FROM assets WHERE algorithm_version=? AND scene_id IN "
            "(SELECT scene_id FROM job_scenes WHERE job_id=?)",
            (self.settings.algorithm_version, row["job_id"]),
        )["count"]
        stats = self.database.fetchone(
            "SELECT COUNT(*) AS count FROM field_stats WHERE algorithm_version=? AND scene_id IN "
            "(SELECT scene_id FROM job_scenes WHERE job_id=?)",
            (self.settings.algorithm_version, row["job_id"]),
        )["count"]
        return assets >= scene_count * field_count * 7 and stats >= scene_count * field_count * 6

    def _upsert_scene(self, job_id, descriptor):
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO scenes(scene_id,provider,external_id,acquisition_time,processing_baseline,cloud_cover_catalog,"
                "source_url,metadata_json,discovered_at) VALUES(?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(scene_id) DO UPDATE SET processing_baseline=excluded.processing_baseline,"
                "cloud_cover_catalog=excluded.cloud_cover_catalog,source_url=excluded.source_url,metadata_json=excluded.metadata_json",
                (descriptor.scene_id, descriptor.provider, descriptor.external_id, descriptor.acquisition_time,
                 descriptor.processing_baseline, descriptor.cloud_cover_catalog, descriptor.source_url,
                 json.dumps(descriptor.metadata, ensure_ascii=False), utc_now()),
            )
            connection.execute(
                "INSERT OR IGNORE INTO job_scenes(job_id,scene_id,state) VALUES(?,?,?)",
                (job_id, descriptor.scene_id, "discovered"),
            )

    def _set_job_scene(self, job_id, scene_id, state, error=None):
        with self.database.transaction() as connection:
            connection.execute(
                "UPDATE job_scenes SET state=?,error=? WHERE job_id=? AND scene_id=?",
                (state, error, job_id, scene_id),
            )

    def _rebuild_alerts(self, threshold=None, min_history=None):
        threshold = self.settings.alert_threshold if threshold is None else float(threshold)
        min_history = self.settings.alert_min_history if min_history is None else int(min_history)
        fields = self.database.fetchall("SELECT field_id FROM fields")
        with self.database.transaction() as connection:
            for field in fields:
                for index_name in ("NDVI", "NDRE", "NDMI", "NDWI", "EVI", "SAVI"):
                    series = self.time_series(field["field_id"], index_name)
                    prior = []
                    for point in series:
                        value = point["median"]
                        if value is None:
                            continue
                        if len(prior) >= min_history:
                            baseline = median(prior)
                            deviation = value - baseline
                            if abs(deviation) >= threshold:
                                rule_id = "median-deviation-v1:{0}:{1}".format(index_name, threshold)
                                alert_id = str(uuid.uuid5(uuid.NAMESPACE_URL, rule_id + ":" + field["field_id"] + ":" + point["scene_id"]))
                                explanation = (
                                    "{0}: медіана {1:.3f}, історична медіана {2:.3f}, відхилення {3:+.3f}; "
                                    "поріг правила ±{4:.2f}. Потрібен огляд, це не діагноз."
                                ).format(index_name, value, baseline, deviation, threshold)
                                connection.execute(
                                    "INSERT OR IGNORE INTO alerts(alert_id,rule_id,field_id,scene_id,index_name,severity,observed_value,"
                                    "baseline_value,deviation,explanation,source_url,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                    (alert_id, rule_id, field["field_id"], point["scene_id"], index_name,
                                     "warning", value, baseline, deviation, explanation, point["source_url"], utc_now()),
                                )
                        prior.append(value)

    def _job_payload(self, row):
        return {
            "job_id": row["job_id"], "provider": row["provider"], "state": row["state"],
            "parameters": json.loads(row["parameters_json"]), "requested_at": row["requested_at"],
            "started_at": row["started_at"], "completed_at": row["completed_at"], "error": row["error"],
            "result": json.loads(row["result_json"]) if row.get("result_json") else None,
        }
