import hashlib
import json
import re
import shutil
import stat
import tempfile
import uuid
import zipfile
from pathlib import Path

import fiona
from pyproj import CRS, Transformer
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, mapping, shape
from shapely.ops import transform, unary_union
from shapely.validation import make_valid

from .database import utc_now


SUPPORTED_EXTENSIONS = {".zip", ".geojson", ".json", ".gpkg"}
FIELD_NAMESPACE = uuid.UUID("6fe9eb78-fb12-4c31-a750-18d5a9fa556c")


class FieldImportError(ValueError):
    pass


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class FieldImporter:
    def __init__(self, database, settings):
        self.database = database
        self.settings = settings

    def import_file(self, source_path, farm_name="Демо-господарство", original_name=None):
        source_path = Path(source_path).resolve()
        if not source_path.is_file():
            raise FieldImportError("Файл меж не знайдено.")
        if source_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise FieldImportError("Підтримуються ZIP Shapefile, GeoJSON та GeoPackage.")
        if source_path.stat().st_size > self.settings.max_upload_bytes:
            raise FieldImportError("Файл перевищує ліміт 100 МБ.")

        source_hash = sha256_file(source_path)
        original_name = Path(original_name or source_path.name).name
        preserved = self.settings.imports_dir / (source_hash[:16] + "_" + original_name)
        if not preserved.exists():
            shutil.copy2(source_path, preserved)

        farm_id = str(uuid.uuid5(FIELD_NAMESPACE, "farm:" + farm_name.strip().casefold()))
        warnings = []
        inserted = []
        duplicates = []
        with tempfile.TemporaryDirectory(prefix="qgis-monitor-import-") as temp_dir:
            datasets = self._datasets(source_path, Path(temp_dir), warnings)
            records = []
            for dataset_path, layer_name in datasets:
                records.extend(self._read_dataset(dataset_path, layer_name, source_hash, original_name, warnings))
            if not records:
                raise FieldImportError("У файлі немає валідних полігональних об'єктів.")

            with self.database.transaction() as connection:
                connection.execute(
                    "INSERT OR IGNORE INTO farms(farm_id,name,created_at) VALUES(?,?,?)",
                    (farm_id, farm_name.strip(), utc_now()),
                )
                for record in records:
                    record["farm_id"] = farm_id
                    record["field_id"] = str(uuid.uuid5(
                        FIELD_NAMESPACE, "{0}:{1}".format(farm_id, record["geometry_sha256"])
                    ))
                    exists = connection.execute(
                        "SELECT field_id FROM fields WHERE farm_id=? AND geometry_sha256=?",
                        (farm_id, record["geometry_sha256"]),
                    ).fetchone()
                    if exists:
                        duplicates.append(exists["field_id"])
                        continue
                    connection.execute(
                        "INSERT INTO fields(field_id,farm_id,name,source_name,source_sha256,geometry_json,"
                        "geometry_sha256,area_ha,crs_original,imported_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (
                            record["field_id"], farm_id, record["name"], record["source_name"],
                            record["source_sha256"], json.dumps(record["geometry"], separators=(",", ":")),
                            record["geometry_sha256"], record["area_ha"], record["crs_original"], utc_now(),
                        ),
                    )
                    inserted.append(record)

                connection.execute(
                    "INSERT INTO audit_log(occurred_at,actor,action,entity_type,entity_id,details_json) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        utc_now(), "local-user", "fields.import", "farm", farm_id,
                        json.dumps({"source_sha256": source_hash, "inserted": len(inserted), "duplicates": len(duplicates)}, ensure_ascii=False),
                    ),
                )

        normalized_path = self.settings.imports_dir / (source_hash[:16] + "_normalized.geojson")
        normalized = {
            "type": "FeatureCollection",
            "name": farm_name,
            "features": [
                {"type": "Feature", "id": item["field_id"], "properties": {"field_id": item["field_id"], "name": item["name"]}, "geometry": item["geometry"]}
                for item in inserted
            ],
        }
        if inserted or not normalized_path.exists():
            normalized_path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "farm_id": farm_id,
            "farm_name": farm_name,
            "source_sha256": source_hash,
            "original_preserved_at": str(preserved),
            "normalized_copy": str(normalized_path),
            "inserted_count": len(inserted),
            "duplicate_count": len(duplicates),
            "duplicate_field_ids": duplicates,
            "field_ids": [item["field_id"] for item in inserted],
            "warnings": warnings,
        }

    def _datasets(self, source_path, temp_dir, warnings):
        if source_path.suffix.lower() != ".zip":
            if source_path.suffix.lower() == ".gpkg":
                layers = fiona.listlayers(str(source_path))
                return [(source_path, layer) for layer in layers]
            return [(source_path, None)]

        with zipfile.ZipFile(source_path) as archive:
            members = archive.infolist()
            total_size = sum(member.file_size for member in members)
            if total_size > self.settings.max_upload_bytes * 5:
                raise FieldImportError("Розпакований ZIP перевищує безпечний ліміт.")
            for member in members:
                if stat.S_ISLNK(member.external_attr >> 16):
                    raise FieldImportError("ZIP містить символічне посилання.")
                resolved = (temp_dir / member.filename).resolve()
                if temp_dir.resolve() not in resolved.parents and resolved != temp_dir.resolve():
                    raise FieldImportError("ZIP містить небезпечний шлях.")
            archive.extractall(temp_dir)
        shapefiles = [item for item in temp_dir.rglob("*") if item.is_file() and item.suffix.casefold() == ".shp"]
        if len(shapefiles) != 1:
            raise FieldImportError("ZIP має містити рівно один .shp файл.")
        shapefile = shapefiles[0]
        siblings = {item.name.casefold() for item in shapefile.parent.iterdir() if item.is_file()}
        required = {shapefile.stem.casefold() + suffix for suffix in (".shp", ".shx", ".dbf", ".prj")}
        missing = required - siblings
        if missing:
            raise FieldImportError("ZIP Shapefile не містить sidecar-файли того самого шару: " + ", ".join(sorted(missing)))
        if shapefile.stem.casefold() + ".cpg" not in siblings:
            warnings.append("Відсутній .cpg; кодування атрибутів визначає драйвер GDAL.")
        return [(shapefile, None)]

    def _read_dataset(self, path, layer_name, source_hash, source_name, warnings):
        kwargs = {"layer": layer_name} if layer_name is not None else {}
        try:
            collection = fiona.open(str(path), **kwargs)
        except Exception as exc:
            raise FieldImportError("Не вдалося відкрити векторний файл: {0}".format(exc)) from exc
        with collection:
            if not collection.crs_wkt and not collection.crs:
                raise FieldImportError("CRS не задано; автоматичне припущення заборонено.")
            source_crs = CRS.from_user_input(collection.crs_wkt or collection.crs)
            transformer = Transformer.from_crs(source_crs, CRS.from_epsg(4326), always_xy=True)
            area_transformer = Transformer.from_crs(CRS.from_epsg(4326), CRS.from_epsg(6933), always_xy=True)
            records = []
            seen = set()
            for index, feature in enumerate(collection):
                if not feature.get("geometry"):
                    warnings.append("Об'єкт {0} пропущено: порожня геометрія.".format(index))
                    continue
                geometry = shape(feature["geometry"])
                geometry = transform(transformer.transform, geometry)
                if not geometry.is_valid:
                    geometry = make_valid(geometry)
                    warnings.append("Геометрію об'єкта {0} виправлено make_valid.".format(index))
                geometry = self._polygonal(geometry)
                if geometry is None or geometry.is_empty:
                    warnings.append("Об'єкт {0} пропущено: геометрія не полігональна.".format(index))
                    continue
                geometry = geometry.normalize()
                canonical = geometry.wkb_hex
                geometry_hash = hashlib.sha256(canonical.encode("ascii")).hexdigest()
                if geometry_hash in seen:
                    warnings.append("Дублікат геометрії у файлі пропущено: {0}.".format(index))
                    continue
                seen.add(geometry_hash)
                properties = dict(feature.get("properties") or {})
                name = self._field_name(properties, index)
                area_ha = transform(area_transformer.transform, geometry).area / 10000.0
                records.append({
                    "name": name,
                    "source_name": source_name,
                    "source_sha256": source_hash,
                    "geometry": mapping(geometry),
                    "geometry_sha256": geometry_hash,
                    "area_ha": area_ha,
                    "crs_original": source_crs.to_string(),
                })
            return records

    def _polygonal(self, geometry):
        if isinstance(geometry, (Polygon, MultiPolygon)):
            return geometry
        if isinstance(geometry, GeometryCollection):
            polygons = [item for item in geometry.geoms if isinstance(item, (Polygon, MultiPolygon))]
            return unary_union(polygons) if polygons else None
        return None

    def _field_name(self, properties, index):
        folded = {str(key).casefold(): value for key, value in properties.items()}
        for key in ("name", "field_name", "field", "назва", "поле"):
            value = folded.get(key)
            if value not in (None, ""):
                return re.sub(r"\s+", " ", str(value)).strip()[:200]
        return "Поле {0}".format(index + 1)
