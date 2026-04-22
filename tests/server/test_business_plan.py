import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook

from codex_qgis_mcp.business_plan import BusinessPlanService
from codex_qgis_mcp.preview_app import create_app


class BusinessPlanServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="business_plan_")
        self.workbook_path = Path(self.temp_dir.name) / "plan.xlsx"
        self._write_workbook(self.workbook_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _write_workbook(self, path: Path):
        workbook = Workbook()
        hidden_sheet = workbook.active
        hidden_sheet.title = "Raw"
        hidden_sheet.sheet_state = "hidden"

        worksheet = workbook.create_sheet("bp 26")
        worksheet["A2"] = "BUSINESS PLAN"
        worksheet["A3"] = "Crop"
        worksheet["B3"] = "Income"
        worksheet["A4"] = "Rapeseed"
        worksheet["B4"] = 10992000
        worksheet["B4"].number_format = "#,##0"
        worksheet["A5"] = "Hidden row"
        worksheet.row_dimensions[5].hidden = True
        worksheet["A6"] = "Прибуток, після урахування ПДВ"
        worksheet["B6"] = 7630320.889
        worksheet["B6"].number_format = "#,##0.0"
        worksheet.merge_cells("A2:B2")
        workbook.save(path)

    def test_service_uses_first_visible_sheet_and_skips_hidden_rows(self):
        service = BusinessPlanService(file_path=self.workbook_path)
        payload = service.get_payload()

        self.assertTrue(payload["available"])
        self.assertEqual(payload["sheet_name"], "bp 26")
        self.assertEqual(payload["range"], "A2:B6")
        self.assertEqual([row["index"] for row in payload["rows"]], [2, 3, 4, 6])
        self.assertEqual(payload["rows"][0]["cells"][0]["colspan"], 2)
        self.assertEqual(payload["rows"][2]["cells"][1]["text"], "10 992 000")
        self.assertEqual(payload["rows"][3]["cells"][1]["text"], "7 630 320,9")
        self.assertIsNone(payload["rows"][0]["cells"][0]["style"]["background"])

    def test_service_reports_unavailable_file(self):
        service = BusinessPlanService(file_path=Path(self.temp_dir.name) / "missing.xlsx")
        payload = service.get_payload()

        self.assertFalse(payload["available"])
        self.assertIn("does not exist", payload["error"])

    def test_preview_endpoint_returns_business_plan_payload(self):
        app = create_app(business_plan_service=BusinessPlanService(file_path=self.workbook_path))
        http = TestClient(app)

        response = http.get("/api/business-plan")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["available"])
        self.assertEqual(payload["sheet_name"], "bp 26")


if __name__ == "__main__":
    unittest.main()
