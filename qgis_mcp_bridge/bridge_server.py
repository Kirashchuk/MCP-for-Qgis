import base64
import json
import re
import secrets
import time
import uuid
from datetime import datetime
from pathlib import Path

from qgis.PyQt.QtCore import QByteArray, QBuffer, QIODevice, QObject, QSize, QVariant, Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtNetwork import QHostAddress, QTcpServer
from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    Qgis,
    QgsDistanceArea,
    QgsExpression,
    QgsJsonExporter,
    QgsGeometry,
    QgsFeatureRequest,
    QgsField,
    QgsMapLayer,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsMessageLog,
    QgsProject,
    QgsRectangle,
    QgsUnitTypes,
    QgsVectorDataProvider,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.core.additions.edit import edit

PLUGIN_NAME = "QGIS MCP Bridge"
PLUGIN_VERSION = "0.1.0"
GEOJSON_EXPORT_CRS_AUTHID = "EPSG:4326"


class BridgeError(Exception):
    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_payload(self):
        return {
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }


class BridgeService:
    def __init__(self, runtime_dir, canvas_getter=None):
        self.runtime_dir = Path(runtime_dir)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir = self.runtime_dir / "backups"
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self.session_info = {}
        self.canvas_getter = canvas_getter

    def configure_session(self, **session_info):
        self.session_info = dict(session_info)

    def call(self, method, params):
        handlers = {
            "qgis_session_status": self.qgis_session_status,
            "qgis_list_layers": self.qgis_list_layers,
            "qgis_describe_layer": self.qgis_describe_layer,
            "qgis_preview_bootstrap": self.qgis_preview_bootstrap,
            "qgis_preview_snapshot": self.qgis_preview_snapshot,
            "qgis_preview_scope": self.qgis_preview_scope,
            "qgis_add_field": self.qgis_add_field,
            "qgis_add_polygon_feature": self.qgis_add_polygon_feature,
            "qgis_set_category_color": self.qgis_set_category_color,
            "qgis_calculate_area_field": self.qgis_calculate_area_field,
            "qgis_update_attribute": self.qgis_update_attribute,
            "qgis_delete_features": self.qgis_delete_features,
        }
        handler = handlers.get(method)
        if handler is None:
            raise BridgeError("unknown_method", "Unknown method: {0}".format(method))
        return handler(**(params or {}))

    def qgis_session_status(self):
        project = QgsProject.instance()
        payload = {
            "plugin_name": PLUGIN_NAME,
            "plugin_version": PLUGIN_VERSION,
            "qgis_version": Qgis.QGIS_VERSION,
            "bridge_status": "listening" if self.session_info else "stopped",
            "project_name": project.baseName(),
            "project_path": project.fileName(),
            "loaded_vector_layer_count": len(self._vector_layers()),
            "connection_file": str(self.runtime_dir / "connection.json"),
        }
        payload.update(self.session_info)
        return payload

    def qgis_list_layers(self):
        layers = [self._layer_summary(layer) for layer in self._vector_layers()]
        return {"count": len(layers), "layers": layers}

    def qgis_describe_layer(self, layer_ref):
        layer = self._resolve_layer(layer_ref)
        return {
            "layer_id": layer.id(),
            "name": layer.name(),
            "source": layer.source(),
            "provider": layer.providerType(),
            "storage_type": layer.dataProvider().storageType(),
            "feature_count": int(layer.featureCount()),
            "selected_count": int(layer.selectedFeatureCount()),
            "geometry_type": QgsWkbTypes.displayString(layer.wkbType()),
            "crs_authid": layer.crs().authid(),
            "provider_capabilities": self._provider_capabilities(layer),
            "area_supported": layer.geometryType() == QgsWkbTypes.PolygonGeometry,
            "fields": [
                {
                    "index": idx,
                    "name": field.name(),
                    "type_name": field.typeName(),
                    "length": field.length(),
                    "precision": field.precision(),
                }
                for idx, field in enumerate(layer.fields())
            ],
        }

    def qgis_preview_scope(self, layer_ref, scope, limit=50):
        layer = self._resolve_layer(layer_ref)
        limit = self._coerce_limit(limit)
        feature_ids = self._resolve_scope_feature_ids(layer, scope)
        request = QgsFeatureRequest().setFilterFids(feature_ids[:limit])
        sample = []
        for feature in layer.getFeatures(request):
            sample.append(
                {
                    "id": int(feature.id()),
                    "attributes": {
                        field.name(): self._json_safe_value(feature[field.name()])
                        for field in layer.fields()
                    },
                }
            )
        return {
            "layer_id": layer.id(),
            "layer_name": layer.name(),
            "matched_count": len(feature_ids),
            "feature_ids": [int(fid) for fid in feature_ids[:limit]],
            "sample": sample,
            "limit": limit,
        }

    def qgis_preview_bootstrap(self):
        canvas = self._require_canvas()
        view = self._serialize_canvas_view(canvas)
        visible_layers = self._preview_canvas_layers(canvas)
        return {
            "project": {
                "name": QgsProject.instance().baseName(),
                "path": QgsProject.instance().fileName(),
            },
            "view": view,
            "layers": [
                {
                    "id": layer.id(),
                    "name": layer.name(),
                    "geometry_type": self._preview_geometry_type(layer),
                    "visible": True,
                    "inspectable": isinstance(layer, QgsVectorLayer),
                }
                for layer in visible_layers
            ],
            "refresh_defaults": {
                "dpi": 96,
            },
        }

    def qgis_preview_snapshot(self, view, visible_layer_ids, inspectable_layer_ids):
        canvas = self._require_canvas()
        visible_layer_ids = self._coerce_string_list(visible_layer_ids, "visible_layer_ids")
        inspectable_layer_ids = self._coerce_string_list(inspectable_layer_ids, "inspectable_layer_ids")
        if any(layer_id not in visible_layer_ids for layer_id in inspectable_layer_ids):
            raise BridgeError(
                "invalid_preview_layers",
                "inspectable_layer_ids must be a subset of visible_layer_ids.",
            )

        preview_view = self._coerce_preview_view(view)
        visible_layers = self._resolve_preview_layers(canvas, visible_layer_ids, vector_only=False)
        inspectable_layers = self._resolve_preview_layers(canvas, inspectable_layer_ids, vector_only=True)
        warnings = []
        png_bytes = self._render_preview_png(canvas, preview_view, visible_layers)
        feature_layers = [
            self._export_preview_layer_geojson(layer, preview_view, warnings)
            for layer in inspectable_layers
        ]
        return {
            "view": preview_view,
            "png_base64": base64.b64encode(png_bytes).decode("ascii"),
            "feature_layers": feature_layers,
            "warnings": list(dict.fromkeys(warnings)),
        }

    def qgis_add_field(
        self,
        layer_ref,
        field_name,
        field_type="text",
        length=254,
        precision=0,
    ):
        started = time.perf_counter()
        warnings = []
        layer = self._resolve_layer(layer_ref)

        if not field_name or not isinstance(field_name, str):
            raise BridgeError("invalid_field_name", "field_name must be a non-empty string.")
        if layer.fields().indexFromName(field_name) >= 0:
            raise BridgeError(
                "duplicate_field",
                "Field already exists: {0}".format(field_name),
                {"field_name": field_name},
            )

        caps = layer.dataProvider().capabilities()
        if not (caps & QgsVectorDataProvider.AddAttributes):
            raise BridgeError(
                "provider_capability_missing",
                "Layer provider does not support adding attributes.",
                {"required_capability": "AddAttributes"},
            )

        qvariant_type, type_name, normalized_length, normalized_precision = self._field_definition(
            field_type,
            length,
            precision,
        )
        backup_path = self._export_backup(layer)

        try:
            with edit(layer):
                if not layer.addAttribute(
                    QgsField(field_name, qvariant_type, type_name, normalized_length, normalized_precision)
                ):
                    raise BridgeError("field_create_failed", "Failed to create field: {0}".format(field_name))
                layer.updateFields()
        except BridgeError:
            raise
        except Exception as exc:
            raise BridgeError("edit_failed", "Add field operation failed.", {"exception": str(exc)})

        field_index = layer.fields().indexFromName(field_name)
        if field_index < 0:
            raise BridgeError("field_create_failed", "Field was not visible after updateFields().")

        return self._mutation_result(
            layer,
            affected_count=0,
            backup_path=backup_path,
            warnings=warnings,
            started=started,
            field_name=field_name,
            field_index=field_index,
            field_type=field_type,
            length=normalized_length,
            precision=normalized_precision,
        )

    def qgis_add_polygon_feature(self, layer_ref, geometry_wkt, attributes=None):
        started = time.perf_counter()
        warnings = []
        layer = self._resolve_layer(layer_ref)
        self._ensure_polygon_layer(layer)

        caps = layer.dataProvider().capabilities()
        if not (caps & QgsVectorDataProvider.AddFeatures):
            raise BridgeError(
                "provider_capability_missing",
                "Layer provider does not support adding features.",
                {"required_capability": "AddFeatures"},
            )

        geometry = self._coerce_polygon_geometry(layer, geometry_wkt)
        if attributes is None:
            attributes = {}
        if not isinstance(attributes, dict):
            raise BridgeError("invalid_attributes", "attributes must be an object when provided.")

        feature = QgsFeature(layer.fields())
        feature.setGeometry(geometry)
        assigned_attributes = {}
        for field_name, value in attributes.items():
            field_index = layer.fields().indexFromName(field_name)
            if field_index < 0:
                raise BridgeError(
                    "unknown_field",
                    "Attribute field does not exist: {0}".format(field_name),
                    {"field_name": field_name},
                )
            feature.setAttribute(field_index, value)
            assigned_attributes[field_name] = self._json_safe_value(value)

        backup_path = self._export_backup(layer)
        try:
            with edit(layer):
                if not layer.addFeature(feature):
                    raise BridgeError("add_feature_failed", "Failed to add polygon feature.")
        except BridgeError:
            raise
        except Exception as exc:
            raise BridgeError("edit_failed", "Add feature operation failed.", {"exception": str(exc)})

        created_feature_id = int(feature.id()) if feature.id() >= 0 else None
        return self._mutation_result(
            layer,
            affected_count=1,
            backup_path=backup_path,
            warnings=warnings,
            started=started,
            feature_id=created_feature_id,
            geometry_type=QgsWkbTypes.displayString(geometry.wkbType()),
            assigned_attributes=assigned_attributes,
        )

    def qgis_set_category_color(self, layer_ref, category_value, color):
        started = time.perf_counter()
        layer = self._resolve_layer(layer_ref)
        renderer = layer.renderer()
        if not isinstance(renderer, QgsCategorizedSymbolRenderer):
            raise BridgeError(
                "unsupported_renderer",
                "Layer renderer is not categorized.",
                {"renderer_type": type(renderer).__name__},
            )

        color_value = QColor(color)
        if not color_value.isValid():
            raise BridgeError("invalid_color", "Color is not valid.", {"color": color})

        categories = renderer.categories()
        match_index = -1
        previous_color = None
        available = []
        for index, category in enumerate(categories):
            category_text = self._category_text(category.value())
            available.append(category_text)
            if category_text == str(category_value):
                match_index = index
                symbol = category.symbol()
                previous_color = symbol.color().name() if symbol is not None else None
                break

        if match_index < 0:
            raise BridgeError(
                "category_not_found",
                "Category was not found in categorized renderer.",
                {"category_value": category_value, "available_categories": available},
            )

        symbol = categories[match_index].symbol().clone()
        symbol.setColor(color_value)
        renderer.updateCategorySymbol(match_index, symbol)
        layer.triggerRepaint()
        layer.emitStyleChanged()
        QgsProject.instance().setDirty(True)

        return {
            "layer_id": layer.id(),
            "layer_name": layer.name(),
            "category_value": str(category_value),
            "previous_color": previous_color,
            "new_color": color_value.name(),
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }

    def qgis_calculate_area_field(
        self,
        layer_ref,
        scope,
        target_field,
        create_if_missing=True,
        unit="m2",
        overwrite=True,
    ):
        started = time.perf_counter()
        warnings = []
        layer = self._resolve_layer(layer_ref)
        self._ensure_polygon_layer(layer)
        self._ensure_scope_dict(scope)
        unit = self._validate_area_unit(unit)
        field_index = layer.fields().indexFromName(target_field)

        caps = layer.dataProvider().capabilities()
        if field_index < 0 and not create_if_missing:
            raise BridgeError(
                "missing_field",
                "Field does not exist: {0}".format(target_field),
                {"target_field": target_field},
            )
        if field_index < 0 and not (caps & QgsVectorDataProvider.AddAttributes):
            raise BridgeError(
                "provider_capability_missing",
                "Layer provider does not support adding attributes.",
                {"required_capability": "AddAttributes"},
            )
        if not (caps & QgsVectorDataProvider.ChangeAttributeValues):
            raise BridgeError(
                "provider_capability_missing",
                "Layer provider does not support changing attribute values.",
                {"required_capability": "ChangeAttributeValues"},
            )

        feature_ids = self._resolve_scope_feature_ids(layer, scope)
        if not feature_ids:
            return self._mutation_result(layer, 0, None, ["No features matched scope."], started, skipped_count=0)

        backup_path = self._export_backup(layer)
        area_calc = self._build_area_calculator(layer, warnings)
        target_unit = self._target_area_unit(unit)
        affected_count = 0
        skipped_count = 0

        try:
            with edit(layer):
                if field_index < 0:
                    if not layer.addAttribute(QgsField(target_field, QVariant.Double, "double", 20, 6)):
                        raise BridgeError("field_create_failed", "Failed to create field: {0}".format(target_field))
                    layer.updateFields()
                    field_index = layer.fields().indexFromName(target_field)
                    if field_index < 0:
                        raise BridgeError("field_create_failed", "Created field is not visible after updateFields().")

                request = QgsFeatureRequest().setFilterFids(feature_ids)
                for feature in layer.getFeatures(request):
                    if not overwrite and not self._is_empty_value(feature[target_field]):
                        skipped_count += 1
                        continue

                    geometry = feature.geometry()
                    if geometry is None or geometry.isEmpty():
                        warnings.append("Feature {0} has empty geometry and was skipped.".format(feature.id()))
                        skipped_count += 1
                        continue

                    raw_area = area_calc.measureArea(geometry)
                    value = area_calc.convertAreaMeasurement(raw_area, target_unit)
                    if not layer.changeAttributeValue(feature.id(), field_index, value):
                        raise BridgeError(
                            "attribute_update_failed",
                            "Failed to write area value for feature {0}.".format(feature.id()),
                        )
                    affected_count += 1
        except BridgeError:
            raise
        except Exception as exc:
            raise BridgeError("edit_failed", "Area calculation failed.", {"exception": str(exc)})

        return self._mutation_result(
            layer,
            affected_count,
            backup_path,
            warnings,
            started,
            skipped_count=skipped_count,
            target_field=target_field,
            unit=unit,
        )

    def qgis_update_attribute(
        self,
        layer_ref,
        scope,
        field_name,
        mode,
        value=None,
        find=None,
        replace=None,
        case_sensitive=False,
    ):
        started = time.perf_counter()
        warnings = []
        layer = self._resolve_layer(layer_ref)
        self._ensure_scope_dict(scope)
        mode = self._validate_update_mode(mode)
        field_index = layer.fields().indexFromName(field_name)
        if field_index < 0:
            raise BridgeError("missing_field", "Field does not exist: {0}".format(field_name))

        caps = layer.dataProvider().capabilities()
        if not (caps & QgsVectorDataProvider.ChangeAttributeValues):
            raise BridgeError(
                "provider_capability_missing",
                "Layer provider does not support changing attribute values.",
                {"required_capability": "ChangeAttributeValues"},
            )

        field = layer.fields()[field_index]
        if mode in ("find_replace", "prefix", "suffix") and field.type() != QVariant.String:
            raise BridgeError(
                "invalid_field_type",
                "Mode {0} requires a string field.".format(mode),
                {"field_name": field_name, "field_type": field.typeName()},
            )

        if mode == "set" and value is None:
            raise BridgeError("missing_value", "Mode 'set' requires 'value'.")
        if mode == "find_replace" and find is None:
            raise BridgeError("missing_find", "Mode 'find_replace' requires 'find'.")

        feature_ids = self._resolve_scope_feature_ids(layer, scope)
        if not feature_ids:
            return self._mutation_result(layer, 0, None, ["No features matched scope."], started, skipped_count=0)

        backup_path = self._export_backup(layer)
        affected_count = 0
        skipped_count = 0

        try:
            with edit(layer):
                request = QgsFeatureRequest().setFilterFids(feature_ids)
                for feature in layer.getFeatures(request):
                    current_value = feature[field_name]
                    new_value = self._compute_updated_value(
                        mode=mode,
                        current_value=current_value,
                        value=value,
                        find=find,
                        replace=replace,
                        case_sensitive=bool(case_sensitive),
                    )
                    if new_value == current_value:
                        skipped_count += 1
                        continue
                    if not layer.changeAttributeValue(feature.id(), field_index, new_value):
                        raise BridgeError(
                            "attribute_update_failed",
                            "Failed to update feature {0}.".format(feature.id()),
                        )
                    affected_count += 1
        except BridgeError:
            raise
        except Exception as exc:
            raise BridgeError("edit_failed", "Attribute update failed.", {"exception": str(exc)})

        return self._mutation_result(
            layer,
            affected_count,
            backup_path,
            warnings,
            started,
            skipped_count=skipped_count,
            field_name=field_name,
            mode=mode,
        )

    def qgis_delete_features(self, layer_ref, scope):
        started = time.perf_counter()
        warnings = []
        layer = self._resolve_layer(layer_ref)
        self._ensure_scope_dict(scope)

        caps = layer.dataProvider().capabilities()
        if not (caps & QgsVectorDataProvider.DeleteFeatures):
            raise BridgeError(
                "provider_capability_missing",
                "Layer provider does not support deleting features.",
                {"required_capability": "DeleteFeatures"},
            )

        feature_ids = self._resolve_scope_feature_ids(layer, scope)
        if not feature_ids:
            return self._mutation_result(layer, 0, None, ["No features matched scope."], started, skipped_count=0)

        backup_path = self._export_backup(layer)
        try:
            with edit(layer):
                for feature_id in feature_ids:
                    if not layer.deleteFeature(feature_id):
                        raise BridgeError(
                            "delete_failed",
                            "Failed to delete feature {0}.".format(feature_id),
                        )
        except BridgeError:
            raise
        except Exception as exc:
            raise BridgeError("edit_failed", "Delete operation failed.", {"exception": str(exc)})

        return self._mutation_result(
            layer,
            len(feature_ids),
            backup_path,
            warnings,
            started,
            skipped_count=0,
        )

    def _vector_layers(self):
        layers = []
        for layer in QgsProject.instance().mapLayers().values():
            if isinstance(layer, QgsVectorLayer) and layer.isValid():
                layers.append(layer)
        return layers

    def _require_canvas(self):
        if self.canvas_getter is None:
            raise BridgeError("preview_unavailable", "Preview is not available without a map canvas.")
        canvas = self.canvas_getter()
        if canvas is None:
            raise BridgeError("preview_unavailable", "Map canvas is not available.")
        return canvas

    def _preview_canvas_layers(self, canvas):
        layers = []
        for layer in canvas.layers():
            if isinstance(layer, QgsMapLayer) and layer.isValid():
                layers.append(layer)
        return layers

    def _preview_vector_layers(self, canvas):
        return [layer for layer in self._preview_canvas_layers(canvas) if isinstance(layer, QgsVectorLayer)]

    def _serialize_canvas_view(self, canvas):
        map_settings = canvas.mapSettings()
        crs = map_settings.destinationCrs()
        extent = canvas.extent()
        center = extent.center()
        canvas_size = canvas.size()
        return {
            "crs_authid": crs.authid(),
            "proj4": crs.toProj(),
            "extent": [
                float(extent.xMinimum()),
                float(extent.yMinimum()),
                float(extent.xMaximum()),
                float(extent.yMaximum()),
            ],
            "center": [float(center.x()), float(center.y())],
            "scale": float(canvas.scale()),
            "rotation": float(canvas.rotation()),
            "canvas_size": [int(canvas_size.width()), int(canvas_size.height())],
        }

    def _coerce_string_list(self, value, field_name):
        if not isinstance(value, list):
            raise BridgeError("invalid_preview_request", "{0} must be a list.".format(field_name))
        result = []
        for item in value:
            if not isinstance(item, str) or not item:
                raise BridgeError(
                    "invalid_preview_request",
                    "{0} must contain non-empty strings.".format(field_name),
                )
            result.append(item)
        return result

    def _coerce_preview_view(self, view):
        if not isinstance(view, dict):
            raise BridgeError("invalid_preview_request", "view must be an object.")

        extent = view.get("extent")
        size = view.get("size") or view.get("canvas_size")
        dpi = view.get("dpi", 96)
        crs_authid = view.get("crs_authid")

        if not isinstance(extent, list) or len(extent) != 4:
            raise BridgeError("invalid_preview_request", "view.extent must contain 4 numbers.")
        try:
            extent_values = [float(item) for item in extent]
        except Exception:
            raise BridgeError("invalid_preview_request", "view.extent must contain numbers.")

        if not isinstance(size, list) or len(size) != 2:
            raise BridgeError("invalid_preview_request", "view.size must contain 2 integers.")
        try:
            width, height = [int(item) for item in size]
        except Exception:
            raise BridgeError("invalid_preview_request", "view.size must contain integers.")
        if width <= 0 or height <= 0:
            raise BridgeError("invalid_preview_request", "view.size values must be greater than zero.")

        try:
            dpi_value = int(dpi)
        except Exception:
            raise BridgeError("invalid_preview_request", "view.dpi must be an integer.")
        if dpi_value < 72 or dpi_value > 300:
            raise BridgeError("invalid_preview_request", "view.dpi must be between 72 and 300.")

        if not crs_authid or not isinstance(crs_authid, str):
            raise BridgeError("invalid_preview_request", "view.crs_authid must be a non-empty string.")
        crs = QgsCoordinateReferenceSystem(crs_authid)
        if not crs.isValid():
            raise BridgeError("invalid_preview_request", "view.crs_authid is not valid.", {"crs_authid": crs_authid})

        normalized_extent = QgsRectangle(*extent_values)
        if normalized_extent.isEmpty():
            raise BridgeError("invalid_preview_request", "view.extent must not be empty.")
        center = normalized_extent.center()

        return {
            "crs_authid": crs.authid(),
            "proj4": crs.toProj(),
            "extent": extent_values,
            "center": [float(center.x()), float(center.y())],
            "size": [width, height],
            "dpi": dpi_value,
        }

    def _resolve_preview_layers(self, canvas, layer_ids, vector_only=False):
        source_layers = self._preview_vector_layers(canvas) if vector_only else self._preview_canvas_layers(canvas)
        available = {layer.id(): layer for layer in source_layers}
        resolved = []
        for layer_id in layer_ids:
            layer = available.get(layer_id)
            if layer is None:
                raise BridgeError(
                    "layer_not_found",
                    "Preview layer not found: {0}".format(layer_id),
                    {"layer_id": layer_id},
                )
            resolved.append(layer)
        return resolved

    def _preview_geometry_type(self, layer):
        if isinstance(layer, QgsVectorLayer):
            return QgsWkbTypes.displayString(layer.wkbType())
        if layer.type() == QgsMapLayer.RasterLayer:
            return "Raster"
        return layer.__class__.__name__

    def _render_preview_png(self, canvas, preview_view, visible_layers):
        map_settings = QgsMapSettings(canvas.mapSettings())
        map_settings.setLayers(visible_layers)
        map_settings.setOutputSize(QSize(preview_view["size"][0], preview_view["size"][1]))
        map_settings.setBackgroundColor(Qt.transparent)
        map_settings.setOutputDpi(preview_view["dpi"])
        map_settings.setExtent(QgsRectangle(*preview_view["extent"]))
        map_settings.setDestinationCrs(QgsCoordinateReferenceSystem(preview_view["crs_authid"]))
        map_settings.setTransformContext(QgsProject.instance().transformContext())

        job = QgsMapRendererParallelJob(map_settings)
        job.start()
        job.waitForFinished()
        image = job.renderedImage()
        if image.isNull():
            raise BridgeError("preview_render_failed", "QGIS returned an empty rendered image.")

        payload = QByteArray()
        buffer = QBuffer(payload)
        if not buffer.open(QIODevice.WriteOnly):
            raise BridgeError("preview_render_failed", "Failed to open PNG output buffer.")
        try:
            if not image.save(buffer, "PNG"):
                raise BridgeError("preview_render_failed", "Failed to encode preview PNG.")
        finally:
            buffer.close()
        return bytes(payload)

    def _export_preview_layer_geojson(self, layer, preview_view, warnings):
        target_crs = QgsCoordinateReferenceSystem(preview_view["crs_authid"])
        target_rect = QgsRectangle(*preview_view["extent"])
        request = QgsFeatureRequest()
        request.setFilterRect(self._transform_preview_extent(layer, target_crs, target_rect, warnings))
        request.setFlags(QgsFeatureRequest.ExactIntersect)

        exporter = QgsJsonExporter(layer, 6)
        features = []
        for feature in layer.getFeatures(request):
            geometry = feature.geometry()
            if geometry is None or geometry.isEmpty():
                continue
            features.append(QgsFeature(feature))

        geojson = json.loads(exporter.exportFeatures(features)) if features else {"type": "FeatureCollection", "features": []}
        return {
            "layer_id": layer.id(),
            "layer_name": layer.name(),
            "geometry_type": QgsWkbTypes.displayString(layer.wkbType()),
            "geojson_crs_authid": GEOJSON_EXPORT_CRS_AUTHID,
            "geojson": geojson,
        }

    def _transform_preview_extent(self, layer, target_crs, target_rect, warnings):
        if layer.crs() == target_crs:
            return target_rect
        transform = QgsCoordinateTransform(target_crs, layer.crs(), QgsProject.instance().transformContext())
        try:
            return transform.transformBoundingBox(target_rect)
        except Exception as exc:
            warnings.append(
                "Layer {0} extent transform fell back to full-layer scan: {1}".format(layer.name(), exc)
            )
            return layer.extent()

    def _layer_summary(self, layer):
        capabilities = int(layer.dataProvider().capabilities())
        return {
            "id": layer.id(),
            "name": layer.name(),
            "provider": layer.providerType(),
            "geometry_type": QgsWkbTypes.displayString(layer.wkbType()),
            "crs_authid": layer.crs().authid(),
            "editable": bool(layer.isEditable() or capabilities > 0),
            "feature_count": int(layer.featureCount()),
            "selected_count": int(layer.selectedFeatureCount()),
            "source": layer.source(),
        }

    def _resolve_layer(self, layer_ref):
        if not layer_ref or not isinstance(layer_ref, str):
            raise BridgeError("invalid_layer_ref", "layer_ref must be a non-empty string.")

        map_layers = QgsProject.instance().mapLayers()
        if layer_ref in map_layers:
            layer = map_layers[layer_ref]
            if isinstance(layer, QgsVectorLayer) and layer.isValid():
                return layer
            raise BridgeError("invalid_layer", "Layer is not a valid vector layer.", {"layer_ref": layer_ref})

        matches = [
            layer
            for layer in self._vector_layers()
            if layer.name() == layer_ref
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise BridgeError(
                "ambiguous_layer_name",
                "Multiple layers match the given name.",
                {
                    "layer_ref": layer_ref,
                    "candidates": [{"id": layer.id(), "name": layer.name()} for layer in matches],
                },
            )
        raise BridgeError("layer_not_found", "Layer not found: {0}".format(layer_ref))

    def _ensure_scope_dict(self, scope):
        if not isinstance(scope, dict):
            raise BridgeError("invalid_scope", "scope must be an object.")

    def _resolve_scope_feature_ids(self, layer, scope):
        self._ensure_scope_dict(scope)
        scope_type = scope.get("type")
        request = QgsFeatureRequest()
        request.setFlags(QgsFeatureRequest.NoGeometry)

        if scope_type == "all":
            pass
        elif scope_type == "selected":
            request.setFilterFids(layer.selectedFeatureIds())
        elif scope_type == "feature_ids":
            raw_ids = scope.get("ids")
            if not isinstance(raw_ids, list):
                raise BridgeError("invalid_scope", "scope.ids must be a list for type 'feature_ids'.")
            request.setFilterFids([int(feature_id) for feature_id in raw_ids])
        elif scope_type == "expression":
            expression_text = scope.get("expression")
            if not expression_text or not isinstance(expression_text, str):
                raise BridgeError("invalid_scope", "scope.expression must be a non-empty string.")
            expression = QgsExpression(expression_text)
            if expression.hasParserError():
                raise BridgeError(
                    "invalid_expression",
                    "Invalid QGIS expression.",
                    {"parser_error": expression.parserErrorString()},
                )
            request = QgsFeatureRequest(expression)
            request.setFlags(QgsFeatureRequest.NoGeometry)
        else:
            raise BridgeError(
                "invalid_scope",
                "Unsupported scope type.",
                {"supported_types": ["all", "selected", "feature_ids", "expression"]},
            )

        return [int(feature.id()) for feature in layer.getFeatures(request)]

    def _export_backup(self, layer):
        timestamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
        backup_path = self.backups_dir / "{timestamp}_{name}_{layer_id}.gpkg".format(
            timestamp=timestamp,
            name=self._slugify(layer.name()),
            layer_id=layer.id()[:8],
        )
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG"
        options.layerName = "{name}_{timestamp}".format(
            name=self._slugify(layer.name()),
            timestamp=timestamp.lower(),
        )

        result_code, new_filename, _, error_message = QgsVectorFileWriter.writeAsVectorFormatV3(
            layer,
            str(backup_path),
            QgsProject.instance().transformContext(),
            options,
        )
        if result_code != QgsVectorFileWriter.NoError:
            raise BridgeError(
                "backup_failed",
                "Failed to export layer backup.",
                {
                    "path": str(backup_path),
                    "error_message": error_message,
                    "result_code": int(result_code),
                },
            )
        return str(Path(new_filename or backup_path))

    def _build_area_calculator(self, layer, warnings):
        area_calc = QgsDistanceArea()
        project = QgsProject.instance()
        area_calc.setSourceCrs(layer.crs(), project.transformContext())
        ellipsoid = project.ellipsoid()
        if ellipsoid and ellipsoid != "NONE":
            area_calc.setEllipsoid(ellipsoid)
        else:
            warnings.append(
                "Project ellipsoid is NONE. Area calculation uses cartesian layer units and may be unsuitable for geographic CRS layers."
            )
        return area_calc

    def _ensure_polygon_layer(self, layer):
        if layer.geometryType() != QgsWkbTypes.PolygonGeometry:
            raise BridgeError(
                "unsupported_geometry",
                "Area calculation requires a polygon layer.",
                {"geometry_type": QgsWkbTypes.displayString(layer.wkbType())},
            )

    def _provider_capabilities(self, layer):
        return {
            "raw": int(layer.dataProvider().capabilities()),
            "text": layer.dataProvider().capabilitiesString(),
        }

    def _coerce_polygon_geometry(self, layer, geometry_wkt):
        if not geometry_wkt or not isinstance(geometry_wkt, str):
            raise BridgeError("invalid_geometry", "geometry_wkt must be a non-empty WKT string.")

        geometry = QgsGeometry.fromWkt(geometry_wkt.strip())
        if geometry is None or geometry.isEmpty():
            raise BridgeError("invalid_geometry", "Failed to parse geometry WKT.")

        if QgsWkbTypes.geometryType(geometry.wkbType()) != QgsWkbTypes.PolygonGeometry:
            raise BridgeError(
                "unsupported_geometry",
                "Geometry must be polygonal.",
                {"geometry_type": QgsWkbTypes.displayString(geometry.wkbType())},
            )

        if QgsWkbTypes.isMultiType(layer.wkbType()) and not QgsWkbTypes.isMultiType(geometry.wkbType()):
            geometry = QgsGeometry.fromWkt(
                "MultiPolygon ({0})".format(geometry.asWkt()[len("Polygon "):])
            )
        elif not QgsWkbTypes.isMultiType(layer.wkbType()) and QgsWkbTypes.isMultiType(geometry.wkbType()):
            raise BridgeError(
                "unsupported_geometry",
                "Layer expects single-part polygons, but geometry is multi-part.",
                {"layer_geometry_type": QgsWkbTypes.displayString(layer.wkbType())},
            )

        if geometry is None or geometry.isEmpty():
            raise BridgeError("invalid_geometry", "Geometry coercion failed.")
        if not geometry.isGeosValid():
            raise BridgeError("invalid_geometry", "Geometry is not GEOS valid.")
        return geometry

    def _validate_area_unit(self, unit):
        if unit not in ("m2", "ha", "km2"):
            raise BridgeError("invalid_unit", "Unsupported area unit.", {"supported_units": ["m2", "ha", "km2"]})
        return unit

    def _target_area_unit(self, unit):
        mapping = {
            "m2": QgsUnitTypes.AreaSquareMeters,
            "ha": QgsUnitTypes.AreaHectares,
            "km2": QgsUnitTypes.AreaSquareKilometers,
        }
        return mapping[unit]

    def _validate_update_mode(self, mode):
        if mode not in ("set", "find_replace", "prefix", "suffix"):
            raise BridgeError(
                "invalid_mode",
                "Unsupported update mode.",
                {"supported_modes": ["set", "find_replace", "prefix", "suffix"]},
            )
        return mode

    def _field_definition(self, field_type, length, precision):
        normalized = (field_type or "text").lower()
        try:
            length = int(length)
            precision = int(precision)
        except Exception:
            raise BridgeError("invalid_field_definition", "length and precision must be integers.")

        if normalized == "text":
            if length <= 0:
                length = 254
            return QVariant.String, "string", length, 0
        if normalized == "integer":
            return QVariant.Int, "integer", max(length, 10), 0
        if normalized == "double":
            if length <= 0:
                length = 20
            if precision < 0:
                precision = 0
            return QVariant.Double, "double", length, precision
        if normalized == "boolean":
            return QVariant.Bool, "boolean", 1, 0

        raise BridgeError(
            "invalid_field_type",
            "Unsupported field type.",
            {"supported_field_types": ["text", "integer", "double", "boolean"]},
        )

    def _compute_updated_value(self, mode, current_value, value=None, find=None, replace=None, case_sensitive=False):
        if mode == "set":
            return value

        text = "" if current_value is None else str(current_value)
        if mode == "prefix":
            return "{0}{1}".format("" if value is None else value, text)
        if mode == "suffix":
            return "{0}{1}".format(text, "" if value is None else value)
        if mode == "find_replace":
            replacement = "" if replace is None else replace
            if case_sensitive:
                return text.replace(str(find), str(replacement))
            pattern = re.compile(re.escape(str(find)), re.IGNORECASE)
            return pattern.sub(str(replacement), text)
        raise BridgeError("invalid_mode", "Unsupported update mode.")

    def _mutation_result(self, layer, affected_count, backup_path, warnings, started, **extra):
        payload = {
            "layer_id": layer.id(),
            "layer_name": layer.name(),
            "affected_count": int(affected_count),
            "backup_path": backup_path,
            "warnings": list(dict.fromkeys(warnings)),
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        }
        payload.update(extra)
        return payload

    def _coerce_limit(self, limit):
        try:
            limit_value = int(limit)
        except Exception:
            raise BridgeError("invalid_limit", "limit must be an integer.")
        if limit_value <= 0:
            raise BridgeError("invalid_limit", "limit must be greater than zero.")
        return min(limit_value, 500)

    def _is_empty_value(self, value):
        return value is None or value == ""

    def _slugify(self, text):
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", text.strip())
        return safe.strip("_") or "layer"

    def _json_safe_value(self, value):
        if isinstance(value, QVariant):
            if value.isNull():
                return None
            value = value.value()

        if isinstance(value, (str, int, float, bool)) or value is None:
            return value
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        if isinstance(value, (list, tuple)):
            return [self._json_safe_value(item) for item in value]
        if isinstance(value, dict):
            return {str(key): self._json_safe_value(item) for key, item in value.items()}
        return str(value)

    def _category_text(self, value):
        value = self._json_safe_value(value)
        if value is None:
            return ""
        return str(value)


class BridgeSocketServer(QObject):
    def __init__(self, runtime_dir, canvas_getter=None, parent=None):
        super().__init__(parent)
        self.runtime_dir = Path(runtime_dir)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.connection_file = self.runtime_dir / "connection.json"
        self.service = BridgeService(self.runtime_dir, canvas_getter=canvas_getter)
        self.server = QTcpServer(self)
        self.server.newConnection.connect(self._on_new_connection)
        self.connections = []
        self.host = "127.0.0.1"
        self.port = None
        self.token = None
        self.session_id = None

    def start(self):
        if self.server.isListening():
            return self.connection_payload()

        if not self.server.listen(QHostAddress.LocalHost, 0):
            raise RuntimeError(self.server.errorString())

        self.port = int(self.server.serverPort())
        self.token = secrets.token_urlsafe(24)
        self.session_id = uuid.uuid4().hex
        self.service.configure_session(
            host=self.host,
            port=self.port,
            session_id=self.session_id,
            plugin_version=PLUGIN_VERSION,
            qgis_version=Qgis.QGIS_VERSION,
            started_at=datetime.utcnow().isoformat() + "Z",
        )
        self._write_connection_file()
        self._log("Bridge listening on {0}:{1}".format(self.host, self.port), Qgis.Info)
        return self.connection_payload()

    def stop(self):
        for connection in list(self.connections):
            connection.close()
        self.connections = []
        if self.server.isListening():
            self.server.close()
        if self.connection_file.exists():
            self.connection_file.unlink()
        self._log("Bridge stopped.", Qgis.Info)

    def is_listening(self):
        return bool(self.server.isListening())

    def connection_payload(self):
        return {
            "host": self.host,
            "port": self.port,
            "token": self.token,
            "session_id": self.session_id,
            "plugin_version": PLUGIN_VERSION,
            "qgis_version": Qgis.QGIS_VERSION,
            "connection_file": str(self.connection_file),
        }

    def _write_connection_file(self):
        payload = self.connection_payload()
        payload["started_at"] = datetime.utcnow().isoformat() + "Z"
        with self.connection_file.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)

    def _on_new_connection(self):
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            connection = _BridgeConnection(socket, self)
            self.connections.append(connection)

    def handle_request(self, payload):
        request_id = payload.get("id")
        try:
            if payload.get("token") != self.token:
                raise BridgeError("invalid_token", "Invalid session token.")
            method = payload.get("method")
            if not method or not isinstance(method, str):
                raise BridgeError("invalid_method", "method must be a non-empty string.")
            params = payload.get("params") or {}
            if not isinstance(params, dict):
                raise BridgeError("invalid_params", "params must be an object.")
            result = self.service.call(method, params)
            return {"id": request_id, "ok": True, "result": result}
        except BridgeError as exc:
            self._log("Bridge error: {0}".format(exc.message), Qgis.Warning)
            return {"id": request_id, "ok": False, "error": exc.to_payload()}
        except Exception as exc:  # pragma: no cover - defensive
            self._log("Unhandled bridge error: {0}".format(exc), Qgis.Critical)
            error = BridgeError("internal_error", "Unhandled bridge error.", {"exception": str(exc)})
            return {"id": request_id, "ok": False, "error": error.to_payload()}

    def remove_connection(self, connection):
        if connection in self.connections:
            self.connections.remove(connection)

    def _log(self, message, level):
        QgsMessageLog.logMessage(message, PLUGIN_NAME, level)


class _BridgeConnection(QObject):
    def __init__(self, socket, bridge_server):
        super().__init__(bridge_server)
        self.socket = socket
        self.bridge_server = bridge_server
        self.buffer = bytearray()
        self.socket.readyRead.connect(self._on_ready_read)
        self.socket.disconnected.connect(self.close)

    def _on_ready_read(self):
        self.buffer.extend(bytes(self.socket.readAll()))
        while b"\n" in self.buffer:
            raw_line, _, remainder = self.buffer.partition(b"\n")
            self.buffer = bytearray(remainder)
            line = raw_line.strip()
            if not line:
                continue
            response = self._handle_line(line)
            self.socket.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
            self.socket.flush()

    def _handle_line(self, line):
        try:
            payload = json.loads(line.decode("utf-8"))
            if not isinstance(payload, dict):
                raise BridgeError("invalid_request", "Request must be a JSON object.")
        except BridgeError as exc:
            return {"id": None, "ok": False, "error": exc.to_payload()}
        except Exception as exc:
            error = BridgeError("invalid_json", "Request is not valid JSON.", {"exception": str(exc)})
            return {"id": None, "ok": False, "error": error.to_payload()}
        return self.bridge_server.handle_request(payload)

    def close(self):
        if self.socket is not None:
            self.socket.deleteLater()
            self.socket = None
        self.bridge_server.remove_connection(self)
        self.deleteLater()


__all__ = [
    "PLUGIN_NAME",
    "PLUGIN_VERSION",
    "BridgeError",
    "BridgeService",
    "BridgeSocketServer",
]
