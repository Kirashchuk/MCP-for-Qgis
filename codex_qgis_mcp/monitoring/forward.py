import argparse
import hashlib
import json
import os
import re
from pathlib import Path

import fiona
from pyproj import CRS, Transformer
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, mapping, shape
from shapely.ops import transform, unary_union
from shapely.validation import explain_validity

from .config import MonitoringSettings
from .fields import FieldImportError, sha256_file
from .service import MonitoringService


DEFAULT_FORWARD_SOURCE = Path(r"C:\Users\user\Desktop\Агро\Shape QGIS Migration\Forward 2023.shp")
REQUIRED_SIDECARS = (".shp", ".shx", ".dbf", ".prj")
OPTIONAL_SIDECARS = (".cpg", ".qpj")
FIELD_CODE = re.compile(r"^\s*СО[ВГР]\s*№\s*\d+[А-ЯA-Z]?\s*$", re.IGNORECASE)


def _json_value(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _properties(feature):
    return {str(key): _json_value(value) for key, value in dict(feature.get("properties") or {}).items()}


def _casefolded(properties):
    return {key.casefold(): value for key, value in properties.items()}


def forward_field_name(properties):
    folded = _casefolded(properties)
    primary = folded.get("field_name")
    if primary not in (None, ""):
        return re.sub(r"\s+", "", str(primary)).strip()
    fallback = folded.get("culture23")
    if fallback not in (None, "") and FIELD_CODE.fullmatch(str(fallback)):
        return re.sub(r"\s+", "", str(fallback)).strip()
    return None


def _polygonal(geometry):
    if isinstance(geometry, (Polygon, MultiPolygon)):
        return geometry
    if isinstance(geometry, GeometryCollection):
        polygons = [item for item in geometry.geoms if isinstance(item, (Polygon, MultiPolygon))]
        return unary_union(polygons) if polygons else None
    return None


def source_manifest(source_path):
    source_path = Path(source_path).resolve()
    if source_path.suffix.casefold() != ".shp" or not source_path.is_file():
        raise FieldImportError("Forward source must be an existing .shp file.")
    components = {}
    missing = []
    for suffix in REQUIRED_SIDECARS:
        component = source_path.with_suffix(suffix)
        if not component.is_file():
            missing.append(component.name)
        else:
            components[suffix] = {"name": component.name, "sha256": sha256_file(component), "bytes": component.stat().st_size}
    if missing:
        raise FieldImportError("Forward Shapefile is missing sidecars: " + ", ".join(missing))
    for suffix in OPTIONAL_SIDECARS:
        component = source_path.with_suffix(suffix)
        if component.is_file():
            components[suffix] = {"name": component.name, "sha256": sha256_file(component), "bytes": component.stat().st_size}
    fingerprint = hashlib.sha256(json.dumps(components, sort_keys=True).encode("utf-8")).hexdigest()
    return {"source_path": str(source_path), "components": components, "fingerprint": fingerprint}


def build_forward_geojson(output_path, source_path=None):
    source_path = Path(source_path or os.environ.get("QGIS_MONITOR_FORWARD_SOURCE") or DEFAULT_FORWARD_SOURCE).resolve()
    output_path = Path(output_path).resolve()
    manifest = source_manifest(source_path)
    features = []
    excluded = []
    invalid_identified = []
    total_source = 0
    with fiona.open(str(source_path)) as collection:
        if not collection.crs_wkt and not collection.crs:
            raise FieldImportError("Forward Shapefile has no CRS.")
        source_crs = CRS.from_user_input(collection.crs_wkt or collection.crs)
        transformer = Transformer.from_crs(source_crs, CRS.from_epsg(4326), always_xy=True)
        for source_index, feature in enumerate(collection):
            total_source += 1
            properties = _properties(feature)
            name = forward_field_name(properties)
            raw_geometry = feature.get("geometry")
            if not raw_geometry:
                excluded.append({"source_index": source_index, "reason": "empty_geometry"})
                continue
            geometry = _polygonal(shape(raw_geometry))
            if geometry is None or geometry.is_empty:
                excluded.append({"source_index": source_index, "reason": "non_polygonal_geometry"})
                continue
            if not name:
                excluded.append({
                    "source_index": source_index,
                    "reason": "missing_field_identifier",
                    "source_id": properties.get("id"),
                })
                continue
            if not geometry.is_valid:
                invalid_identified.append({
                    "source_index": source_index,
                    "field_name": name,
                    "reason": explain_validity(geometry),
                })
            geometry_wgs84 = transform(transformer.transform, geometry)
            features.append({
                "type": "Feature",
                "id": "forward-source-{0}".format(source_index),
                "properties": {
                    "name": name,
                    "source_index": source_index,
                    "source_id": properties.get("id"),
                    "source_area": properties.get("Area"),
                    "area_dron": properties.get("Area_dron"),
                    "culture_2023": properties.get("Culture23"),
                    "culture_2024": properties.get("Cult 2024"),
                    "source_geometry_valid": geometry.is_valid,
                },
                "geometry": mapping(geometry_wgs84),
            })
    report = {
        "source": manifest,
        "source_crs": source_crs.to_string(),
        "source_feature_count": total_source,
        "included_field_count": len(features),
        "excluded_feature_count": len(excluded),
        "excluded": excluded,
        "invalid_identified_count": len(invalid_identified),
        "invalid_identified": invalid_identified,
        "name_policy": "Field_Name, then field-code-shaped Culture23; unlabeled geometries excluded",
    }
    payload = {
        "type": "FeatureCollection",
        "name": "Forward — full farm",
        "forward_import_report": report,
        "features": features,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
    return report


def prepare_forward_farm(service=None, source_path=None, farm_name="Forward"):
    service = service or MonitoringService()
    derivative = service.settings.runtime_root / "fixtures" / "forward_full_farm.geojson"
    report = build_forward_geojson(derivative, source_path=source_path)
    imported = service.import_fields(derivative, farm_name=farm_name, source_name="Forward 2023 — reviewed full-farm derivative.geojson")
    farm = service.database.fetchone("SELECT farm_id FROM farms WHERE name=?", (farm_name,))
    totals = service.database.fetchone(
        "SELECT COUNT(*) AS field_count,ROUND(SUM(area_ha),2) AS area_ha FROM fields WHERE farm_id=?",
        (farm["farm_id"],),
    )
    result = {
        "farm_id": farm["farm_id"],
        "farm_name": farm_name,
        "derivative": str(derivative),
        "report": report,
        "import": imported,
        "totals": totals,
    }
    service.database.audit(
        "forward.full_farm.prepared", "farm", farm["farm_id"],
        {"source_fingerprint": report["source"]["fingerprint"], "included": report["included_field_count"],
         "excluded": report["excluded_feature_count"], "field_count": totals["field_count"], "area_ha": totals["area_ha"]},
        actor="local-operator",
    )
    return result


def main():
    parser = argparse.ArgumentParser(description="Prepare and import every identifiable Forward field.")
    parser.add_argument("--source", default=None, help="Path to the canonical Forward .shp file.")
    parser.add_argument("--runtime", default=None, help="Monitoring runtime directory.")
    parser.add_argument("--farm-name", default="Forward")
    args = parser.parse_args()
    settings = MonitoringSettings(
        runtime_root=Path(args.runtime).resolve() if args.runtime else MonitoringSettings.from_env().runtime_root,
        provider=os.environ.get("QGIS_MONITOR_PROVIDER", "mock").strip().lower(),
    )
    service = MonitoringService(settings=settings)
    print(json.dumps(prepare_forward_farm(service, args.source, args.farm_name), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
