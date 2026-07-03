from typing import Any, Literal

import mcp.types as types
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from .bridge_client import BridgeClient


class ScopeInput(BaseModel):
    type: Literal["all", "selected", "feature_ids", "expression"]
    ids: list[int] | None = Field(default=None, description="Used only when type is 'feature_ids'.")
    expression: str | None = Field(default=None, description="Used only when type is 'expression'.")

    def to_bridge(self):
        return self.model_dump(exclude_none=True)


READ_ONLY = types.ToolAnnotations(
    title="QGIS Read Tool",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

MUTATING = types.ToolAnnotations(
    title="QGIS Mutating Tool",
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=False,
)


def create_mcp_server(client=None):
    bridge_client = client or BridgeClient()
    mcp = FastMCP("qgis")
    monitoring_service = None

    def monitor():
        nonlocal monitoring_service
        if monitoring_service is None:
            from .monitoring import MonitoringService
            monitoring_service = MonitoringService()
        return monitoring_service

    @mcp.tool(
        name="qgis_session_status",
        description="Return QGIS bridge status, QGIS version, current project information, and vector layer count.",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def qgis_session_status() -> dict[str, Any]:
        return bridge_client.call("qgis_session_status")

    @mcp.tool(
        name="qgis_list_layers",
        description="List loaded vector layers from the active QGIS session.",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def qgis_list_layers() -> dict[str, Any]:
        return bridge_client.call("qgis_list_layers")

    @mcp.tool(
        name="qgis_describe_layer",
        description="Describe one vector layer by exact layer id or exact unique layer name.",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def qgis_describe_layer(layer_ref: str) -> dict[str, Any]:
        return bridge_client.call("qgis_describe_layer", {"layer_ref": layer_ref})

    @mcp.tool(
        name="qgis_preview_scope",
        description="Preview the matched feature ids and sample attributes for a scope before mutating data.",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def qgis_preview_scope(layer_ref: str, scope: ScopeInput, limit: int = 50) -> dict[str, Any]:
        return bridge_client.call(
            "qgis_preview_scope",
            {
                "layer_ref": layer_ref,
                "scope": scope.to_bridge(),
                "limit": limit,
            },
        )

    @mcp.tool(
        name="qgis_add_field",
        description="Add a new field to a vector layer with automatic backup and without populating values.",
        annotations=MUTATING,
        structured_output=True,
    )
    def qgis_add_field(
        layer_ref: str,
        field_name: str,
        field_type: Literal["text", "integer", "double", "boolean"] = "text",
        length: int = 254,
        precision: int = 0,
    ) -> dict[str, Any]:
        return bridge_client.call(
            "qgis_add_field",
            {
                "layer_ref": layer_ref,
                "field_name": field_name,
                "field_type": field_type,
                "length": length,
                "precision": precision,
            },
        )

    @mcp.tool(
        name="qgis_add_polygon_feature",
        description="Create one new polygon feature in a polygon layer from WKT geometry and optional attribute values, with automatic backup.",
        annotations=MUTATING,
        structured_output=True,
    )
    def qgis_add_polygon_feature(
        layer_ref: str,
        geometry_wkt: str,
        attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return bridge_client.call(
            "qgis_add_polygon_feature",
            {
                "layer_ref": layer_ref,
                "geometry_wkt": geometry_wkt,
                "attributes": attributes,
            },
        )

    @mcp.tool(
        name="qgis_set_category_color",
        description="Change the color of a single category in a categorized layer renderer.",
        annotations=MUTATING,
        structured_output=True,
    )
    def qgis_set_category_color(layer_ref: str, category_value: str, color: str) -> dict[str, Any]:
        return bridge_client.call(
            "qgis_set_category_color",
            {
                "layer_ref": layer_ref,
                "category_value": category_value,
                "color": color,
            },
        )

    @mcp.tool(
        name="qgis_calculate_area_field",
        description="Calculate polygon area for a scoped set of features and write it to a target field with automatic backup.",
        annotations=MUTATING,
        structured_output=True,
    )
    def qgis_calculate_area_field(
        layer_ref: str,
        scope: ScopeInput,
        target_field: str,
        create_if_missing: bool = True,
        unit: Literal["m2", "ha", "km2"] = "m2",
        overwrite: bool = True,
    ) -> dict[str, Any]:
        return bridge_client.call(
            "qgis_calculate_area_field",
            {
                "layer_ref": layer_ref,
                "scope": scope.to_bridge(),
                "target_field": target_field,
                "create_if_missing": create_if_missing,
                "unit": unit,
                "overwrite": overwrite,
            },
        )

    @mcp.tool(
        name="qgis_update_attribute",
        description="Update or rename attribute values for a scoped set of features with automatic backup.",
        annotations=MUTATING,
        structured_output=True,
    )
    def qgis_update_attribute(
        layer_ref: str,
        scope: ScopeInput,
        field_name: str,
        mode: Literal["set", "find_replace", "prefix", "suffix"],
        value: str | int | float | bool | None = None,
        find: str | None = None,
        replace: str | None = None,
        case_sensitive: bool = False,
    ) -> dict[str, Any]:
        return bridge_client.call(
            "qgis_update_attribute",
            {
                "layer_ref": layer_ref,
                "scope": scope.to_bridge(),
                "field_name": field_name,
                "mode": mode,
                "value": value,
                "find": find,
                "replace": replace,
                "case_sensitive": case_sensitive,
            },
        )

    @mcp.tool(
        name="qgis_delete_features",
        description="Delete a scoped set of features from a vector layer with automatic backup.",
        annotations=MUTATING,
        structured_output=True,
    )
    def qgis_delete_features(layer_ref: str, scope: ScopeInput) -> dict[str, Any]:
        return bridge_client.call(
            "qgis_delete_features",
            {
                "layer_ref": layer_ref,
                "scope": scope.to_bridge(),
            },
        )

    @mcp.tool(
        name="monitoring_status",
        description="Return field-monitoring mode, freshness, counts, latest acquisition and recent jobs.",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def monitoring_status() -> dict[str, Any]:
        return monitor().overview()

    @mcp.tool(
        name="monitoring_import_fields",
        description="Import a local ZIP Shapefile, GeoJSON or GeoPackage into an immutable normalized field set.",
        annotations=MUTATING,
        structured_output=True,
    )
    def monitoring_import_fields(path: str, farm_name: str = "Демо-господарство") -> dict[str, Any]:
        return monitor().import_fields(path, farm_name=farm_name)

    @mcp.tool(
        name="monitoring_run_job",
        description="Run an idempotent monitoring job using explicit provider/date/cloud filters; mock is offline and never reported as live.",
        annotations=MUTATING,
        structured_output=True,
    )
    def monitoring_run_job(
        provider: Literal["mock", "cdse", "cdse_cog"] = "mock",
        start_date: str | None = None,
        end_date: str | None = None,
        max_cloud_cover: float = 80.0,
    ) -> dict[str, Any]:
        return monitor().run_job(provider, start_date, end_date, max_cloud_cover)

    @mcp.tool(
        name="monitoring_job_status",
        description="Return state, provenance summary and per-scene results for one monitoring job.",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def monitoring_job_status(job_id: str) -> dict[str, Any]:
        result = monitor().get_job(job_id)
        return result or {"job_id": job_id, "state": "not_found"}

    @mcp.tool(
        name="monitoring_report",
        description="Return field time series and explainable rule-based alerts without making an agronomic diagnosis.",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def monitoring_report(field_id: str, index_name: Literal["NDVI", "NDRE", "NDMI", "NDWI", "EVI", "SAVI"] = "NDVI") -> dict[str, Any]:
        return {
            "field_id": field_id,
            "index": index_name,
            "points": monitor().time_series(field_id, index_name),
            "alerts": [item for item in monitor().alerts() if item["field_id"] == field_id and item["index_name"] == index_name],
            "disclaimer": "Індекси є сигналами для огляду, а не агрономічним діагнозом.",
        }

    @mcp.tool(
        name="monitoring_alerts",
        description="Return all active explainable rule-based monitoring alerts with field, scene and source links.",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def monitoring_alerts() -> dict[str, Any]:
        return {
            "alerts": monitor().alerts(),
            "disclaimer": "Алерти вказують на потребу огляду, а не встановлюють агрономічний діагноз.",
        }

    @mcp.tool(
        name="monitoring_qgis_qa_manifest",
        description="Return a typed read-only list of generated GeoTIFF/COG assets for manual QGIS QA and visualisation.",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def monitoring_qgis_qa_manifest(limit: int = 100) -> dict[str, Any]:
        return monitor().qgis_qa_manifest(limit=limit)

    return mcp


def main():
    create_mcp_server().run(transport="stdio")


if __name__ == "__main__":
    main()
