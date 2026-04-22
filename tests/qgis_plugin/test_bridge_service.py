import shutil
import tempfile
import unittest
import json
import base64
from pathlib import Path

from qgis.PyQt.QtCore import QSize, QVariant
from qgis.PyQt.QtGui import QColor
from qgis.core import (
    QgsApplication,
    QgsCategorizedSymbolRenderer,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsMapSettings,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsRendererCategory,
    QgsSymbol,
    QgsVectorLayer,
)

from qgis_mcp_bridge.bridge_server import BridgeError, BridgeService


APP = None


def setUpModule():
    global APP
    APP = QgsApplication([], False)
    APP.initQgis()


def tearDownModule():
    global APP
    if APP is not None:
        APP.exitQgis()
        APP = None


class BridgeServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp(prefix="qgis_mcp_bridge_test_"))
        QgsProject.instance().clear()
        QgsProject.instance().setEllipsoid("WGS84")
        self.canvas = _FakeCanvas()
        self.service = BridgeService(self.temp_dir, canvas_getter=lambda: self.canvas)
        self.service.configure_session(host="127.0.0.1", port=9999, session_id="test-session")

    def tearDown(self):
        QgsProject.instance().clear()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_resolve_layer_by_id_and_duplicate_name_error(self):
        layer_one = self._make_point_layer("duplicate")
        self._make_point_layer("duplicate")

        resolved = self.service._resolve_layer(layer_one.id())
        self.assertEqual(resolved.id(), layer_one.id())

        with self.assertRaises(BridgeError) as ctx:
            self.service._resolve_layer("duplicate")
        self.assertEqual(ctx.exception.code, "ambiguous_layer_name")
        self.assertEqual(len(ctx.exception.details["candidates"]), 2)

    def test_preview_scope_expression(self):
        layer = self._make_point_layer("points")
        result = self.service.qgis_preview_scope(
            layer.id(),
            {"type": "expression", "expression": "\"name\" = 'beta'"},
            limit=10,
        )
        self.assertEqual(result["matched_count"], 1)
        self.assertEqual(result["sample"][0]["attributes"]["name"], "beta")

    def test_list_layers_returns_serializable_summaries(self):
        self._make_point_layer("points")
        result = self.service.qgis_list_layers()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["layers"][0]["name"], "points")
        self.assertIn("editable", result["layers"][0])

    def test_add_text_field_leaves_values_empty(self):
        layer = self._make_point_layer("points")
        result = self.service.qgis_add_field(
            layer_ref=layer.id(),
            field_name="TEST_AI",
            field_type="text",
            length=50,
        )
        self.assertEqual(result["field_name"], "TEST_AI")
        self.assertTrue(Path(result["backup_path"]).exists())
        self.assertGreaterEqual(layer.fields().indexFromName("TEST_AI"), 0)

        feature = next(layer.getFeatures())
        self.assertIsNone(feature["TEST_AI"])

    def test_add_polygon_feature_creates_backup_and_feature(self):
        layer = self._make_polygon_layer("created")
        result = self.service.qgis_add_polygon_feature(
            layer_ref=layer.id(),
            geometry_wkt="Polygon ((40 0, 48 0, 48 8, 40 8, 40 0))",
            attributes={"name": "created-poly"},
        )
        self.assertEqual(result["affected_count"], 1)
        self.assertTrue(Path(result["backup_path"]).exists())
        self.assertEqual(layer.featureCount(), 3)

        names = sorted(feature["name"] for feature in layer.getFeatures())
        self.assertEqual(names, ["created-poly", "poly-0", "poly-1"])

    def test_json_safe_value_handles_qvariant_null(self):
        self.assertIsNone(self.service._json_safe_value(QVariant()))

    def test_preview_scope_result_is_json_serializable(self):
        layer = self._make_point_layer("points")
        result = self.service.qgis_preview_scope(layer.id(), {"type": "all"}, limit=1)
        json.dumps(result, ensure_ascii=False)

    def test_preview_bootstrap_serializes_canvas_state(self):
        layer = self._make_point_layer("points")
        self.canvas.set_layers([layer])
        result = self.service.qgis_preview_bootstrap()
        self.assertEqual(result["project"]["name"], "")
        self.assertEqual(result["view"]["crs_authid"], "EPSG:4326")
        self.assertEqual(result["view"]["canvas_size"], [640, 480])
        self.assertEqual(result["layers"][0]["id"], layer.id())
        self.assertTrue(result["layers"][0]["inspectable"])

    def test_preview_snapshot_returns_png_and_geojson(self):
        layer = self._make_polygon_layer("preview-polygons")
        self.canvas.set_layers([layer])
        bootstrap = self.service.qgis_preview_bootstrap()
        view = {
            "crs_authid": bootstrap["view"]["crs_authid"],
            "extent": bootstrap["view"]["extent"],
            "size": [320, 240],
            "dpi": 96,
        }
        result = self.service.qgis_preview_snapshot(
            view=view,
            visible_layer_ids=[layer.id()],
            inspectable_layer_ids=[layer.id()],
        )
        image_bytes = base64.b64decode(result["png_base64"])
        self.assertGreater(len(image_bytes), 100)
        self.assertEqual(result["view"]["crs_authid"], view["crs_authid"])
        self.assertEqual(result["feature_layers"][0]["layer_id"], layer.id())
        self.assertEqual(result["feature_layers"][0]["geojson_crs_authid"], "EPSG:4326")
        json.dumps(result["feature_layers"][0]["geojson"], ensure_ascii=False)

    def test_set_category_color_updates_categorized_renderer(self):
        layer = self._make_polygon_layer("categorized")
        categories = []
        for value, hex_color in [("Rapes", "#0000ff"), ("Soy", "#00ff00")]:
            symbol = QgsSymbol.defaultSymbol(layer.geometryType())
            symbol.setColor(QColor(hex_color))
            categories.append(QgsRendererCategory(value, symbol, value))
        renderer = QgsCategorizedSymbolRenderer("Culture", categories)
        layer.setRenderer(renderer)

        result = self.service.qgis_set_category_color(
            layer_ref=layer.id(),
            category_value="Rapes",
            color="#ffc0cb",
        )
        self.assertEqual(result["category_value"], "Rapes")
        self.assertEqual(result["new_color"], "#ffc0cb")
        renderer_after = layer.renderer()
        category = renderer_after.categories()[0]
        self.assertEqual(category.symbol().color().name(), "#ffc0cb")

    def test_calculate_area_field_creates_backup_and_updates_values(self):
        layer = self._make_polygon_layer("polygons")
        result = self.service.qgis_calculate_area_field(
            layer_ref=layer.id(),
            scope={"type": "all"},
            target_field="area_m2",
            create_if_missing=False,
            unit="m2",
            overwrite=True,
        )

        self.assertEqual(result["affected_count"], 2)
        self.assertTrue(Path(result["backup_path"]).exists())

        refreshed = next(layer.getFeatures())
        self.assertGreater(refreshed["area_m2"], 90.0)

    def test_update_attribute_and_delete_features(self):
        layer = self._make_point_layer("mutations")
        update = self.service.qgis_update_attribute(
            layer_ref=layer.id(),
            scope={"type": "expression", "expression": "\"name\" = 'alpha'"},
            field_name="name",
            mode="prefix",
            value="X-",
        )
        self.assertEqual(update["affected_count"], 1)
        self.assertTrue(Path(update["backup_path"]).exists())

        names = sorted(feature["name"] for feature in layer.getFeatures())
        self.assertEqual(names, ["X-alpha", "beta"])

        delete = self.service.qgis_delete_features(
            layer_ref=layer.id(),
            scope={"type": "expression", "expression": "\"name\" = 'beta'"},
        )
        self.assertEqual(delete["affected_count"], 1)
        self.assertTrue(Path(delete["backup_path"]).exists())
        self.assertEqual(layer.featureCount(), 1)

    def _make_point_layer(self, name):
        layer = QgsVectorLayer("Point?crs=EPSG:4326&field=name:string", name, "memory")
        provider = layer.dataProvider()
        features = []
        for index, label in enumerate(["alpha", "beta"]):
            feature = QgsFeature(layer.fields())
            feature["name"] = label
            feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(30 + index, 50 + index)))
            features.append(feature)
        provider.addFeatures(features)
        QgsProject.instance().addMapLayer(layer)
        self.canvas.set_extent(layer.extent())
        return layer

    def _make_polygon_layer(self, name):
        layer = QgsVectorLayer("Polygon?crs=EPSG:3857&field=name:string", name, "memory")
        provider = layer.dataProvider()
        provider.addAttributes([QgsField("area_m2", QVariant.Double)])
        layer.updateFields()

        features = []
        for index, x in enumerate([0, 20]):
            feature = QgsFeature(layer.fields())
            feature["name"] = "poly-{0}".format(index)
            feature.setGeometry(
                QgsGeometry.fromWkt(
                    "Polygon (({x} 0, {x1} 0, {x1} 10, {x} 10, {x} 0))".format(
                        x=x,
                        x1=x + 10,
                    )
                )
            )
            features.append(feature)
        provider.addFeatures(features)
        QgsProject.instance().addMapLayer(layer)
        self.canvas.set_extent(layer.extent())
        return layer


class _FakeCanvas:
    def __init__(self):
        self._layers = []
        self._extent = QgsRectangle(0, 0, 1, 1)
        self._rotation = 0.0
        self._scale = 1000.0
        self._size = QSize(640, 480)
        self._map_settings = QgsMapSettings()
        self._map_settings.setOutputSize(self._size)

    def mapSettings(self):
        return QgsMapSettings(self._map_settings)

    def extent(self):
        return QgsRectangle(self._extent)

    def scale(self):
        return self._scale

    def rotation(self):
        return self._rotation

    def size(self):
        return QSize(self._size)

    def layers(self):
        return list(self._layers)

    def set_layers(self, layers):
        self._layers = list(layers)
        self._map_settings.setLayers(self._layers)
        if self._layers:
            self._map_settings.setDestinationCrs(self._layers[0].crs())

    def set_extent(self, extent):
        self._extent = QgsRectangle(extent)
        self._map_settings.setExtent(self._extent)


if __name__ == "__main__":
    unittest.main()
