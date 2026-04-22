from __future__ import annotations

import math
import os
import re
from colorsys import hls_to_rgb, rgb_to_hls
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.styles.colors import COLOR_INDEX
from openpyxl.utils import get_column_letter
from openpyxl.xml.functions import fromstring


SUMMARY_END_MARKER = "прибуток, після урахування пдв"


class BusinessPlanError(RuntimeError):
    pass


@dataclass(frozen=True)
class MergeSpec:
    min_row: int
    max_row: int
    min_col: int
    max_col: int
    anchor_row: int
    anchor_col: int
    rowspan: int
    colspan: int

    def contains(self, row: int, col: int) -> bool:
        return self.min_row <= row <= self.max_row and self.min_col <= col <= self.max_col


class BusinessPlanService:
    def __init__(self, file_path: str | Path | None = None, sheet_name: str | None = None):
        self._file_path = Path(file_path).expanduser() if file_path else None
        self._sheet_name = sheet_name
        self._cached_mtime_ns: int | None = None
        self._cached_path: str | None = None
        self._cached_sheet_name: str | None = None
        self._cached_payload: dict[str, Any] | None = None

    def get_payload(self) -> dict[str, Any]:
        try:
            workbook_path = self._resolve_file_path()
        except BusinessPlanError as exc:
            return self._unavailable_payload(str(exc))

        sheet_name = self._sheet_name or os.getenv("QGIS_MCP_BUSINESS_PLAN_SHEET")
        try:
            stat = workbook_path.stat()
        except OSError as exc:
            return self._unavailable_payload("Business plan file is not readable: {0}".format(exc))

        if (
            self._cached_payload is not None
            and self._cached_mtime_ns == stat.st_mtime_ns
            and self._cached_path == str(workbook_path)
            and self._cached_sheet_name == (sheet_name or "")
        ):
            return self._cached_payload

        try:
            payload = self._build_payload(workbook_path, sheet_name)
        except Exception as exc:  # pragma: no cover - defensive guard for live workbook parsing
            return self._unavailable_payload("Business plan parsing failed: {0}".format(exc), workbook_path=workbook_path)

        self._cached_mtime_ns = stat.st_mtime_ns
        self._cached_path = str(workbook_path)
        self._cached_sheet_name = sheet_name or ""
        self._cached_payload = payload
        return payload

    def _resolve_file_path(self) -> Path:
        explicit = self._file_path or os.getenv("QGIS_MCP_BUSINESS_PLAN_FILE")
        if not explicit:
            raise BusinessPlanError("Business plan file is not configured.")
        path = Path(explicit).expanduser()
        if not path.exists():
            raise BusinessPlanError("Business plan file does not exist: {0}".format(path))
        return path

    def _build_payload(self, workbook_path: Path, configured_sheet_name: str | None) -> dict[str, Any]:
        workbook = load_workbook(workbook_path, data_only=True)
        worksheet = self._select_worksheet(workbook, configured_sheet_name)
        theme_colors = self._load_theme_colors(workbook)
        bounds = self._detect_summary_bounds(worksheet)

        visible_rows = [row for row in range(bounds["row_start"], bounds["row_end"] + 1) if not worksheet.row_dimensions[row].hidden]
        visible_cols = [
            col
            for col in range(bounds["col_start"], bounds["col_end"] + 1)
            if not worksheet.column_dimensions[get_column_letter(col)].hidden
        ]
        merges = self._build_merge_specs(worksheet, bounds, visible_rows, visible_cols)

        columns = []
        for col in visible_cols:
            width = worksheet.column_dimensions[get_column_letter(col)].width or 12.0
            columns.append(
                {
                    "index": col,
                    "letter": get_column_letter(col),
                    "width_px": max(42, int(width * 7 + 5)),
                }
            )

        rows = []
        for row in visible_rows:
            row_cells = []
            for col in visible_cols:
                merge = self._find_merge(merges, row, col)
                if merge is not None and (merge.anchor_row != row or merge.anchor_col != col):
                    continue

                source_row = merge.min_row if merge is not None else row
                source_col = merge.min_col if merge is not None else col
                cell = worksheet.cell(row=source_row, column=source_col)
                row_cells.append(
                    {
                        "row": row,
                        "col": col,
                        "rowspan": merge.rowspan if merge is not None else 1,
                        "colspan": merge.colspan if merge is not None else 1,
                        "text": self._format_display_value(cell.value, cell.number_format),
                        "style": self._extract_style(cell, cell.value, theme_colors),
                    }
                )

            height = worksheet.row_dimensions[row].height
            rows.append(
                {
                    "index": row,
                    "height_px": int(height * 1.333) if height else None,
                    "cells": row_cells,
                }
            )

        return {
            "available": True,
            "file_name": workbook_path.name,
            "file_path": str(workbook_path),
            "sheet_name": worksheet.title,
            "range": "{0}{1}:{2}{3}".format(
                get_column_letter(bounds["col_start"]),
                bounds["row_start"],
                get_column_letter(bounds["col_end"]),
                bounds["row_end"],
            ),
            "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "columns": columns,
            "rows": rows,
        }

    def _select_worksheet(self, workbook, configured_sheet_name: str | None):
        if configured_sheet_name:
            if configured_sheet_name not in workbook.sheetnames:
                raise BusinessPlanError("Worksheet not found: {0}".format(configured_sheet_name))
            return workbook[configured_sheet_name]

        for worksheet in workbook.worksheets:
            if worksheet.sheet_state == "visible":
                return worksheet

        return workbook.active

    def _detect_summary_bounds(self, worksheet) -> dict[str, int]:
        visible_rows = [row for row in range(1, worksheet.max_row + 1) if not worksheet.row_dimensions[row].hidden]
        visible_cols = [
            col
            for col in range(1, worksheet.max_column + 1)
            if not worksheet.column_dimensions[get_column_letter(col)].hidden
        ]

        row_start = None
        row_end = None
        for row in visible_rows:
            if row > 120:
                break
            values = [worksheet.cell(row=row, column=col).value for col in visible_cols]
            if row_start is None and any(self._has_visible_value(value) for value in values):
                row_start = row
            if any(SUMMARY_END_MARKER in self._normalize_text(value) for value in values):
                row_end = row
                break

        if row_start is None:
            raise BusinessPlanError("No visible data found in the selected worksheet.")
        if row_end is None:
            raise BusinessPlanError("Could not detect the business plan summary block.")

        col_start = None
        col_end = None
        for col in visible_cols:
            column_has_value = any(
                self._has_visible_value(worksheet.cell(row=row, column=col).value)
                for row in range(row_start, row_end + 1)
                if not worksheet.row_dimensions[row].hidden
            )
            if column_has_value:
                col_start = col if col_start is None else min(col_start, col)
                col_end = col if col_end is None else max(col_end, col)

        if col_start is None or col_end is None:
            raise BusinessPlanError("Could not detect the visible business plan columns.")

        return {
            "row_start": row_start,
            "row_end": row_end,
            "col_start": col_start,
            "col_end": col_end,
        }

    def _build_merge_specs(self, worksheet, bounds: dict[str, int], visible_rows: list[int], visible_cols: list[int]) -> list[MergeSpec]:
        merges = []

        for merged_range in worksheet.merged_cells.ranges:
            if (
                merged_range.max_row < bounds["row_start"]
                or merged_range.min_row > bounds["row_end"]
                or merged_range.max_col < bounds["col_start"]
                or merged_range.min_col > bounds["col_end"]
            ):
                continue

            rows_in_range = [row for row in visible_rows if merged_range.min_row <= row <= merged_range.max_row]
            cols_in_range = [col for col in visible_cols if merged_range.min_col <= col <= merged_range.max_col]
            if not rows_in_range or not cols_in_range:
                continue

            merges.append(
                MergeSpec(
                    min_row=merged_range.min_row,
                    max_row=merged_range.max_row,
                    min_col=merged_range.min_col,
                    max_col=merged_range.max_col,
                    anchor_row=rows_in_range[0],
                    anchor_col=cols_in_range[0],
                    rowspan=len(rows_in_range),
                    colspan=len(cols_in_range),
                )
            )

        return merges

    def _find_merge(self, merges: list[MergeSpec], row: int, col: int) -> MergeSpec | None:
        for merge in merges:
            if merge.anchor_row == row and merge.anchor_col == col:
                return merge
        for merge in merges:
            if merge.contains(row, col):
                return merge
        return None

    def _extract_style(self, cell, value: Any, theme_colors: dict[int, str]) -> dict[str, Any]:
        return {
            "background": self._resolve_fill_color(cell, theme_colors),
            "color": "#000000",
            "font_family": cell.font.name or "Segoe UI",
            "font_size_px": int((cell.font.sz or 11) * 1.333),
            "font_weight": 700 if cell.font.bold else 400,
            "font_style": "italic" if cell.font.italic else "normal",
            "text_align": self._resolve_alignment(cell.alignment.horizontal, value),
            "vertical_align": self._resolve_vertical_alignment(cell.alignment.vertical),
            "wrap": bool(cell.alignment.wrap_text),
            "border": {
                "top": self._border_css(cell.border.top, theme_colors),
                "right": self._border_css(cell.border.right, theme_colors),
                "bottom": self._border_css(cell.border.bottom, theme_colors),
                "left": self._border_css(cell.border.left, theme_colors),
            },
        }

    def _resolve_fill_color(self, cell, theme_colors: dict[int, str]) -> str | None:
        fill_type = getattr(cell.fill, "fill_type", None)
        if not fill_type or fill_type == "none":
            return None
        return self._resolve_color(cell.fill.fgColor, theme_colors)

    def _resolve_alignment(self, alignment: str | None, value: Any) -> str:
        if alignment in {"left", "center", "right", "justify"}:
            return alignment
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return "right"
        return "left"

    def _resolve_vertical_alignment(self, alignment: str | None) -> str:
        if alignment == "top":
            return "top"
        if alignment == "bottom":
            return "bottom"
        return "middle"

    def _border_css(self, border_side, theme_colors: dict[int, str]) -> str | None:
        style = getattr(border_side, "style", None)
        if not style:
            return None
        width = {
            "thin": 1,
            "medium": 2,
            "thick": 3,
            "double": 3,
            "hair": 1,
            "dashed": 1,
            "dotted": 1,
        }.get(style, 1)
        color = self._resolve_color(getattr(border_side, "color", None), theme_colors) or "#2c241a"
        return "{0}px solid {1}".format(width, color)

    def _resolve_color(self, color, theme_colors: dict[int, str]) -> str | None:
        if color is None:
            return None

        color_type = getattr(color, "type", None)
        if color_type == "rgb":
            rgb = getattr(color, "rgb", None)
            if isinstance(rgb, str):
                return self._normalize_hex(rgb)
            return None

        if color_type == "theme":
            theme_index = getattr(color, "theme", None)
            if theme_index is None:
                return None
            base = theme_colors.get(theme_index)
            if not base:
                return None
            return self._apply_tint(base, getattr(color, "tint", 0.0) or 0.0)

        if color_type == "indexed":
            indexed = getattr(color, "indexed", None)
            if indexed is None or indexed >= len(COLOR_INDEX):
                return None
            return self._normalize_hex(COLOR_INDEX[indexed])

        return None

    def _load_theme_colors(self, workbook) -> dict[int, str]:
        if not workbook.loaded_theme:
            return {}

        root = fromstring(workbook.loaded_theme)
        namespace = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
        color_scheme = root.find(".//a:clrScheme", namespace)
        if color_scheme is None:
            return {}

        theme_colors = {}
        for index, color in enumerate(list(color_scheme)):
            if not list(color):
                continue
            node = list(color)[0]
            value = node.attrib.get("lastClr") or node.attrib.get("val")
            if value:
                theme_colors[index] = value.upper()
        return theme_colors

    def _apply_tint(self, rgb_hex: str, tint: float) -> str | None:
        normalized = self._normalize_hex(rgb_hex)
        if normalized is None:
            return None
        if math.isclose(tint, 0.0, abs_tol=1e-9):
            return normalized

        red = int(normalized[1:3], 16) / 255.0
        green = int(normalized[3:5], 16) / 255.0
        blue = int(normalized[5:7], 16) / 255.0
        hue, lightness, saturation = rgb_to_hls(red, green, blue)
        if tint < 0:
            lightness = max(0.0, lightness * (1.0 + tint))
        else:
            lightness = min(1.0, lightness + (1.0 - lightness) * tint)
        tinted_red, tinted_green, tinted_blue = hls_to_rgb(hue, lightness, saturation)
        return "#{0:02X}{1:02X}{2:02X}".format(
            round(tinted_red * 255),
            round(tinted_green * 255),
            round(tinted_blue * 255),
        )

    def _normalize_hex(self, value: str | None) -> str | None:
        if not value or not isinstance(value, str):
            return None
        cleaned = value.strip().lstrip("#")
        if cleaned in {"00000000", "000000"}:
            return None
        if len(cleaned) == 8:
            cleaned = cleaned[2:]
        if len(cleaned) != 6:
            return None
        return "#{0}".format(cleaned.upper())

    def _format_display_value(self, value: Any, number_format: str) -> str:
        if value is None:
            return ""

        if isinstance(value, str):
            text = value.strip()
            if text.startswith("#"):
                return "-"
            return text

        if isinstance(value, datetime):
            return value.strftime("%d.%m.%Y")

        if isinstance(value, date):
            return value.strftime("%d.%m.%Y")

        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"

        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if isinstance(value, float) and not math.isfinite(value):
                return ""
            decimals = self._infer_decimal_places(number_format, value)
            return self._format_number(value, decimals)

        return str(value)

    def _infer_decimal_places(self, number_format: str, value: float | int) -> int:
        format_section = (number_format or "General").split(";")[0]
        format_section = re.sub(r'"[^"]*"', "", format_section)
        format_section = format_section.replace("\\", "")
        placeholder_only = "".join(char for char in format_section if char in "#0.,")
        dot_match = re.search(r"\.([0#]+)$", placeholder_only)
        if dot_match:
            return len(dot_match.group(1))
        comma_match = re.search(r",([0#]+)$", placeholder_only)
        if comma_match and len(comma_match.group(1)) < 3:
            return len(comma_match.group(1))
        if isinstance(value, float) and not math.isclose(value, round(value), abs_tol=1e-9):
            return 2 if abs(value) < 100 else 1
        return 0

    def _format_number(self, value: float | int, decimals: int) -> str:
        formatted = "{0:,.{1}f}".format(value, decimals)
        if decimals == 0:
            formatted = formatted.split(".")[0]
        integer_part, dot, fractional_part = formatted.partition(".")
        integer_part = integer_part.replace(",", " ")
        if not dot or not fractional_part:
            return integer_part
        return "{0},{1}".format(integer_part, fractional_part.rstrip("0") or "0")

    def _has_visible_value(self, value: Any) -> bool:
        if value is None:
            return False
        if isinstance(value, str) and not value.strip():
            return False
        return True

    def _normalize_text(self, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip().lower()

    def _unavailable_payload(self, error: str, workbook_path: Path | None = None) -> dict[str, Any]:
        return {
            "available": False,
            "error": error,
            "file_path": str(workbook_path) if workbook_path else str(self._file_path or os.getenv("QGIS_MCP_BUSINESS_PLAN_FILE") or ""),
        }


__all__ = ["BusinessPlanError", "BusinessPlanService"]
