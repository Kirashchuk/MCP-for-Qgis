import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path

import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.features import geometry_mask
from rasterio.shutil import copy as rio_copy
from rasterio.windows import Window, transform as window_transform
from shapely.geometry import mapping, shape
from shapely.ops import transform as geometry_transform

from .database import utc_now


INVALID_SCL = {0, 1, 3, 7, 8, 9, 10, 11}
OBSCURED_SCL = {3, 7, 8, 9, 10, 11}
INDEX_DEFINITIONS = {
    "NDVI": {"formula": "(B08-B04)/(B08+B04)", "bands": ["B08", "B04"]},
    "NDRE": {"formula": "(B8A-B05)/(B8A+B05)", "bands": ["B8A", "B05"]},
    "NDMI": {"formula": "(B08-B11)/(B08+B11)", "bands": ["B08", "B11"]},
    "NDWI": {"formula": "(B03-B08)/(B03+B08)", "bands": ["B03", "B08"]},
    "EVI": {"formula": "2.5*(B08-B04)/(B08+6*B04-7.5*B02+1)", "bands": ["B08", "B04", "B02"]},
    "SAVI": {"formula": "1.5*(B08-B04)/(B08+B04+0.5)", "bands": ["B08", "B04"]},
}


def safe_divide(numerator, denominator):
    output = np.full(numerator.shape, np.nan, dtype="float32")
    np.divide(numerator, denominator, out=output, where=np.abs(denominator) > 1e-8)
    return output


def calculate_indices(bands):
    return {
        "NDVI": safe_divide(bands["B08"] - bands["B04"], bands["B08"] + bands["B04"]),
        "NDRE": safe_divide(bands["B8A"] - bands["B05"], bands["B8A"] + bands["B05"]),
        "NDMI": safe_divide(bands["B08"] - bands["B11"], bands["B08"] + bands["B11"]),
        "NDWI": safe_divide(bands["B03"] - bands["B08"], bands["B03"] + bands["B08"]),
        "EVI": safe_divide(2.5 * (bands["B08"] - bands["B04"]), bands["B08"] + 6 * bands["B04"] - 7.5 * bands["B02"] + 1),
        "SAVI": safe_divide(1.5 * (bands["B08"] - bands["B04"]), bands["B08"] + bands["B04"] + 0.5),
    }


class EoPipeline:
    def __init__(self, database, settings):
        self.database = database
        self.settings = settings

    def process_scene(self, scene_raster, fields, job_id):
        scene = scene_raster.descriptor
        indices = calculate_indices(scene_raster.bands)
        spectral_valid = np.ones(scene_raster.scl.shape, dtype=bool)
        for band in scene_raster.bands.values():
            spectral_valid &= np.isfinite(band)
        scl_valid = ~np.isin(scene_raster.scl, list(INVALID_SCL))
        scene_valid = scl_valid & spectral_valid
        created_files = []
        staged_records = []
        try:
            for field in fields:
                field_geometry = shape(json.loads(field["geometry_json"]))
                transformer = Transformer.from_crs("EPSG:4326", scene_raster.crs, always_xy=True)
                projected = geometry_transform(transformer.transform, field_geometry)
                inside = geometry_mask(
                    [mapping(projected)],
                    out_shape=scene_raster.scl.shape,
                    transform=scene_raster.transform,
                    invert=True,
                    all_touched=False,
                )
                rows, cols = np.where(inside)
                if rows.size == 0:
                    continue
                if not np.any(inside & spectral_valid):
                    # A catalogue scene/tile can intersect the farm envelope while
                    # having no pixel coverage for this particular field.
                    continue
                row_min, row_max = int(rows.min()), int(rows.max()) + 1
                col_min, col_max = int(cols.min()), int(cols.max()) + 1
                window = Window(col_min, row_min, col_max - col_min, row_max - row_min)
                crop_transform = window_transform(window, scene_raster.transform)
                field_valid = inside & scene_valid
                total_pixels = int(inside.sum())
                obscured_pixels = int((inside & np.isin(scene_raster.scl, list(OBSCURED_SCL))).sum())
                cloud_percent = 100.0 * obscured_pixels / total_pixels if total_pixels else 100.0

                rgb = np.stack([
                    scene_raster.bands["B04"][row_min:row_max, col_min:col_max],
                    scene_raster.bands["B03"][row_min:row_max, col_min:col_max],
                    scene_raster.bands["B02"][row_min:row_max, col_min:col_max],
                ])
                rgb_valid = field_valid[row_min:row_max, col_min:col_max]
                relative = Path(field["field_id"]) / scene.scene_id / self.settings.algorithm_version / "true_color.tif"
                final_path = self.settings.assets_dir / relative
                temp_path = self.settings.staging_dir / job_id / relative
                temp_path.parent.mkdir(parents=True, exist_ok=True)
                self._write_true_color_cog(temp_path, rgb, rgb_valid, crop_transform, scene_raster.crs)
                output_hash = self._publish(temp_path, final_path, created_files)
                provenance = self._provenance(
                    field,
                    scene,
                    "TRUE_COLOR",
                    output_hash,
                    "R=B04, G=B03, B=B02; fixed 0..0.30 reflectance stretch and gamma 1/2.2",
                )
                staged_records.append((field, scene, "TRUE_COLOR", final_path, output_hash, provenance, None))

                for index_name, array in indices.items():
                    masked = np.where(field_valid, array, np.nan).astype("float32")
                    cropped = masked[row_min:row_max, col_min:col_max]
                    values = masked[field_valid & np.isfinite(masked)]
                    stats = self._stats(values, total_pixels, cloud_percent)
                    relative = Path(field["field_id"]) / scene.scene_id / self.settings.algorithm_version / (index_name.lower() + ".tif")
                    final_path = self.settings.assets_dir / relative
                    temp_path = self.settings.staging_dir / job_id / relative
                    temp_path.parent.mkdir(parents=True, exist_ok=True)
                    self._write_cog(temp_path, cropped, crop_transform, scene_raster.crs)
                    output_hash = self._publish(temp_path, final_path, created_files)
                    provenance = self._provenance(
                        field, scene, index_name, output_hash, INDEX_DEFINITIONS[index_name]["formula"]
                    )
                    staged_records.append((field, scene, index_name, final_path, output_hash, provenance, stats))

            with self.database.transaction() as connection:
                for field, scene, index_name, final_path, output_hash, provenance, stats in staged_records:
                    asset_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "{0}:{1}:{2}:{3}".format(
                        field["field_id"], scene.scene_id, index_name, self.settings.algorithm_version
                    )))
                    connection.execute(
                        "INSERT OR IGNORE INTO assets(asset_id,field_id,scene_id,index_name,path,sha256,algorithm_version,provenance_json,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (asset_id, field["field_id"], scene.scene_id, index_name, str(final_path), output_hash,
                         self.settings.algorithm_version, json.dumps(provenance, ensure_ascii=False), utc_now()),
                    )
                    if stats is not None:
                        connection.execute(
                            "INSERT OR REPLACE INTO field_stats(field_id,scene_id,index_name,mean,median,minimum,maximum,p10,p90,std,"
                            "valid_pixels,total_pixels,valid_percent,cloud_percent,algorithm_version) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (field["field_id"], scene.scene_id, index_name, stats["mean"], stats["median"],
                             stats["minimum"], stats["maximum"], stats["p10"], stats["p90"], stats["std"],
                             stats["valid_pixels"], stats["total_pixels"], stats["valid_percent"], stats["cloud_percent"],
                             self.settings.algorithm_version),
                        )
            return {"asset_count": len(staged_records), "field_count": len({record[0]["field_id"] for record in staged_records})}
        except Exception:
            for path in created_files:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        finally:
            shutil.rmtree(self.settings.staging_dir / job_id, ignore_errors=True)

    def _stats(self, values, total_pixels, cloud_percent):
        valid_percent = 100.0 * int(values.size) / total_pixels if total_pixels else 0.0
        if values.size == 0:
            return {key: None for key in ("mean", "median", "minimum", "maximum", "p10", "p90", "std")} | {
                "valid_pixels": 0, "total_pixels": total_pixels, "valid_percent": valid_percent, "cloud_percent": cloud_percent
            }
        return {
            "mean": float(np.mean(values)), "median": float(np.median(values)),
            "minimum": float(np.min(values)), "maximum": float(np.max(values)),
            "p10": float(np.percentile(values, 10)), "p90": float(np.percentile(values, 90)),
            "std": float(np.std(values)), "valid_pixels": int(values.size),
            "total_pixels": total_pixels, "valid_percent": valid_percent, "cloud_percent": cloud_percent,
        }

    def _write_cog(self, path, array, transform, crs):
        path = Path(path)
        intermediate = path.with_suffix(".tmp.tif")
        output = np.where(np.isfinite(array), array, -9999.0).astype("float32")
        profile = {
            "driver": "GTiff", "height": output.shape[0], "width": output.shape[1], "count": 1,
            "dtype": "float32", "crs": crs, "transform": transform, "nodata": -9999.0,
            "compress": "deflate", "tiled": output.shape[0] >= 16 and output.shape[1] >= 16,
        }
        if profile["tiled"]:
            profile.update(blockxsize=min(256, max(16, (output.shape[1] // 16) * 16)), blockysize=min(256, max(16, (output.shape[0] // 16) * 16)))
        with rasterio.open(intermediate, "w", **profile) as dataset:
            dataset.write(output, 1)
            dataset.update_tags(ALGORITHM_VERSION=self.settings.algorithm_version, NODATA_POLICY="-9999 excluded")
        try:
            rio_copy(intermediate, path, driver="COG", compress="DEFLATE", blocksize=256, overview_resampling="average")
            intermediate.unlink(missing_ok=True)
        except Exception:
            os.replace(intermediate, path)

    def _write_true_color_cog(self, path, rgb, valid, transform, crs):
        path = Path(path)
        intermediate = path.with_suffix(".tmp.tif")
        display = np.clip(rgb / 0.30, 0.0, 1.0) ** (1.0 / 2.2)
        display = np.nan_to_num(display, nan=0.0, posinf=1.0, neginf=0.0)
        output = np.rint(display * 255.0).astype("uint8")
        output[:, ~valid] = 0
        height, width = output.shape[1:]
        profile = {
            "driver": "GTiff", "height": height, "width": width, "count": 3,
            "dtype": "uint8", "crs": crs, "transform": transform,
            "compress": "deflate", "photometric": "RGB", "tiled": height >= 16 and width >= 16,
        }
        if profile["tiled"]:
            profile.update(
                blockxsize=min(256, max(16, (width // 16) * 16)),
                blockysize=min(256, max(16, (height // 16) * 16)),
            )
        with rasterio.open(intermediate, "w", **profile) as dataset:
            dataset.write(output)
            dataset.write_mask(valid.astype("uint8") * 255)
            dataset.update_tags(
                ALGORITHM_VERSION=self.settings.algorithm_version,
                DISPLAY_STRETCH="0..0.30 gamma 1/2.2",
            )
        try:
            rio_copy(
                intermediate, path, driver="COG", compress="DEFLATE",
                blocksize=256, overview_resampling="average",
            )
            intermediate.unlink(missing_ok=True)
        except Exception:
            os.replace(intermediate, path)

    def _provenance(self, field, scene, index_name, output_hash, formula):
        mosaic_tiles = scene.metadata.get("mosaic_tiles") or []
        if mosaic_tiles:
            catalogue_sources = {"mosaic_tiles": [{
                "external_id": tile.get("external_id"),
                "cdse_stac_item": tile.get("cdse_stac_item") or tile.get("source_url"),
                "earth_search_item": tile.get("earth_search_item"),
                "earth_search_id": tile.get("earth_search_id"),
            } for tile in mosaic_tiles]}
            source_assets = {
                tile.get("external_id"): tile.get("asset_provenance") or {}
                for tile in mosaic_tiles
            }
        else:
            catalogue_sources = {
                "cdse_stac_item": scene.metadata.get("cdse_stac_item"),
                "earth_search_item": scene.metadata.get("earth_search_item"),
            }
            source_assets = scene.metadata.get("asset_provenance")
        return {
            "algorithm_version": self.settings.algorithm_version,
            "index": index_name,
            "formula": formula,
            "band_mapping": {
                "B02": "Sentinel-2 blue 10 m", "B03": "green 10 m", "B04": "red 10 m",
                "B05": "red-edge 20 m→10 m bilinear", "B08": "NIR 10 m",
                "B8A": "narrow NIR 20 m→10 m bilinear", "B11": "SWIR 20 m→10 m bilinear",
                "SCL": "scene classification 20 m→10 m nearest",
            },
            "target_resolution_m": 10,
            "resampling": {"spectral": "bilinear for 20 m bands", "categorical_scl": "nearest"},
            "invalid_scl_classes": sorted(INVALID_SCL),
            "cloud_percent_scl_classes": sorted(OBSCURED_SCL),
            "nodata_policy": "NaN internally; -9999 in index GeoTIFF; mask band in RGB; excluded from statistics",
            "source_scene_id": scene.scene_id,
            "source_external_id": scene.external_id,
            "source_url": scene.source_url,
            "catalogue_sources": catalogue_sources,
            "source_assets": source_assets,
            "spectral_harmonization": scene.metadata.get(
                "spectral_harmonization",
                "Sentinel Hub Process API harmonizeValues=true",
            ),
            "provider": scene.provider,
            "acquisition_time": scene.acquisition_time,
            "processing_baseline": scene.processing_baseline,
            "field_geometry_sha256": field["geometry_sha256"],
            "output_sha256": output_hash,
            "created_at": utc_now(),
        }

    def refresh_provenance(self, scene, fields):
        field_by_id = {field["field_id"]: field for field in fields}
        rows = self.database.fetchall(
            "SELECT asset_id,field_id,index_name,sha256 FROM assets "
            "WHERE scene_id=? AND algorithm_version=?",
            (scene.scene_id, self.settings.algorithm_version),
        )
        with self.database.transaction() as connection:
            for row in rows:
                field = field_by_id.get(row["field_id"])
                if field is None:
                    continue
                formula = (
                    "R=B04, G=B03, B=B02; fixed 0..0.30 reflectance stretch and gamma 1/2.2"
                    if row["index_name"] == "TRUE_COLOR"
                    else INDEX_DEFINITIONS[row["index_name"]]["formula"]
                )
                provenance = self._provenance(field, scene, row["index_name"], row["sha256"], formula)
                connection.execute(
                    "UPDATE assets SET provenance_json=? WHERE asset_id=?",
                    (json.dumps(provenance, ensure_ascii=False), row["asset_id"]),
                )
        return len(rows)

    def _publish(self, temp_path, final_path, created_files):
        final_path.parent.mkdir(parents=True, exist_ok=True)
        output_hash = self._sha256(temp_path)
        if final_path.exists():
            if self._sha256(final_path) != output_hash:
                raise RuntimeError("Deterministic output conflict; existing COG was preserved: " + str(final_path))
            temp_path.unlink()
            return output_hash
        os.replace(temp_path, final_path)
        created_files.append(final_path)
        return output_hash

    def _sha256(self, path):
        digest = hashlib.sha256()
        with Path(path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
