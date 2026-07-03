import argparse
import json
import os
from pathlib import Path

import fiona
from pyproj import CRS, Transformer
from shapely.geometry import mapping, shape
from shapely.ops import transform

from .forward import prepare_forward_farm
from .service import MonitoringService


DEFAULT_SOURCE = Path(r"C:\Users\user\Desktop\Агро\Shape QGIS Migration\Forward 2023.shp")


def build_demo_geojson(output_path, source_path=None):
    source_path = Path(source_path or os.environ.get("QGIS_MONITOR_DEMO_SOURCE", DEFAULT_SOURCE))
    provenance = {"kind": "synthetic", "source": None}
    if source_path.is_file():
        with fiona.open(str(source_path)) as collection:
            feature = next(iter(collection))
            source_crs = CRS.from_user_input(collection.crs_wkt or collection.crs)
            transformer = Transformer.from_crs(source_crs, "EPSG:4326", always_xy=True)
            geometry = transform(transformer.transform, shape(feature["geometry"]))
            properties = dict(feature.get("properties") or {})
            name = next((str(value) for value in properties.values() if value not in (None, "")), "Forward — demo field")
            provenance = {"kind": "local-source-copy", "source": str(source_path), "source_crs": source_crs.to_string()}
    else:
        geometry = shape({
            "type": "Polygon",
            "coordinates": [[[33.3700, 50.8300], [33.3820, 50.8300], [33.3820, 50.8380], [33.3700, 50.8380], [33.3700, 50.8300]]],
        })
        name = "Синтетичне поле — demo"
    payload = {
        "type": "FeatureCollection",
        "name": "Forward monitoring demo",
        "demo_provenance": provenance,
        "features": [{"type": "Feature", "properties": {"name": name}, "geometry": mapping(geometry)}],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return provenance


def prepare_demo(service=None, source_path=None):
    service = service or MonitoringService()
    existing = service.database.fetchone("SELECT COUNT(*) AS count FROM fields")["count"]
    imported = None
    if not existing:
        resolved_source = Path(source_path or os.environ.get("QGIS_MONITOR_DEMO_SOURCE", DEFAULT_SOURCE))
        if resolved_source.is_file():
            imported = prepare_forward_farm(service, resolved_source, farm_name="Forward")
            provenance = {
                "kind": "local-source-full-farm-copy",
                "source": str(resolved_source),
                "included_fields": imported["report"]["included_field_count"],
                "excluded_geometries": imported["report"]["excluded_feature_count"],
            }
        else:
            fixture_path = service.settings.runtime_root / "fixtures" / "forward_demo.geojson"
            provenance = build_demo_geojson(fixture_path, source_path=source_path)
            imported = service.import_fields(fixture_path, farm_name="Forward — локальний demo")
    else:
        provenance = {"kind": "existing-runtime", "field_count": existing}
    job = service.run_job(provider="mock", start_date="2026-06-01", end_date="2026-06-30", max_cloud_cover=80)
    return {
        "demo": True,
        "live": False,
        "label": "OFFLINE MOCK — НЕ LIVE",
        "field_fixture": provenance,
        "import": imported,
        "job": job,
        "dashboard": "http://127.0.0.1:8765/monitoring",
    }


def main():
    parser = argparse.ArgumentParser(description="Prepare the deterministic offline field-monitoring demo.")
    parser.add_argument("--source", default=None, help="Optional local polygon dataset; first feature is copied.")
    args = parser.parse_args()
    print(json.dumps(prepare_demo(source_path=args.source), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
