import json
import os
import socketserver
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from codex_qgis_mcp.bridge_client import BridgeClient, QgisBridgeError
from codex_qgis_mcp.server import ScopeInput, create_mcp_server


class _MockBridgeHandler(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline()
        payload = json.loads(line.decode("utf-8"))
        self.server.requests.append(payload)
        response = self.server.response_factory(payload)
        self.wfile.write((json.dumps(response) + "\n").encode("utf-8"))


class _MockBridgeServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True

    def __init__(self, server_address, response_factory):
        super().__init__(server_address, _MockBridgeHandler)
        self.response_factory = response_factory
        self.requests = []


class BridgeClientTests(unittest.TestCase):
    def test_load_connection_info(self):
        with tempfile.TemporaryDirectory(prefix="bridge_client_") as temp_dir:
            connection_path = Path(temp_dir) / "connection.json"
            connection_path.write_text(
                json.dumps({"host": "127.0.0.1", "port": 4242, "token": "abc", "session_id": "sid"}),
                encoding="utf-8",
            )
            client = BridgeClient(connection_path=connection_path)
            info = client.load_connection_info()
            self.assertEqual(info.host, "127.0.0.1")
            self.assertEqual(info.port, 4242)
            self.assertEqual(info.token, "abc")
            self.assertEqual(info.session_id, "sid")

    def test_bridge_client_round_trip_and_error_mapping(self):
        with tempfile.TemporaryDirectory(prefix="bridge_client_") as temp_dir:
            connection_path = Path(temp_dir) / "connection.json"

            def success_response(payload):
                return {"id": payload["id"], "ok": True, "result": {"method": payload["method"], "params": payload["params"]}}

            with _MockBridgeServer(("127.0.0.1", 0), success_response) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                connection_path.write_text(
                    json.dumps({"host": "127.0.0.1", "port": server.server_address[1], "token": "secret"}),
                    encoding="utf-8",
                )
                client = BridgeClient(connection_path=connection_path)
                result = client.call("qgis_list_layers", {"limit": 5})
                self.assertEqual(result["method"], "qgis_list_layers")
                self.assertEqual(result["params"]["limit"], 5)
                self.assertEqual(server.requests[0]["token"], "secret")
                server.shutdown()
                thread.join(timeout=5)

            def error_response(payload):
                return {
                    "id": payload["id"],
                    "ok": False,
                    "error": {
                        "code": "layer_not_found",
                        "message": "Layer not found.",
                        "details": {"layer_ref": "missing"},
                    },
                }

            with _MockBridgeServer(("127.0.0.1", 0), error_response) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                connection_path.write_text(
                    json.dumps({"host": "127.0.0.1", "port": server.server_address[1], "token": "secret"}),
                    encoding="utf-8",
                )
                client = BridgeClient(connection_path=connection_path)
                with self.assertRaises(QgisBridgeError) as ctx:
                    client.call("qgis_describe_layer", {"layer_ref": "missing"})
                self.assertEqual(ctx.exception.code, "layer_not_found")
                self.assertEqual(ctx.exception.details["layer_ref"], "missing")
                server.shutdown()
                thread.join(timeout=5)

    def test_server_registers_expected_tools_and_starts(self):
        server = create_mcp_server(client=BridgeClient(connection_path=Path("missing.json")))
        tool_names = sorted(server._tool_manager._tools.keys())
        self.assertEqual(
            tool_names,
            [
                "monitoring_alerts",
                "monitoring_import_fields",
                "monitoring_job_status",
                "monitoring_qgis_qa_manifest",
                "monitoring_report",
                "monitoring_run_job",
                "monitoring_status",
                "qgis_add_field",
                "qgis_add_polygon_feature",
                "qgis_calculate_area_field",
                "qgis_delete_features",
                "qgis_describe_layer",
                "qgis_list_layers",
                "qgis_preview_scope",
                "qgis_session_status",
                "qgis_set_category_color",
                "qgis_update_attribute",
            ],
        )
        scope = ScopeInput(type="feature_ids", ids=[1, 2, 3])
        self.assertEqual(scope.to_bridge(), {"type": "feature_ids", "ids": [1, 2, 3]})

        with tempfile.TemporaryDirectory(prefix="bridge_server_start_") as temp_dir:
            connection_path = Path(temp_dir) / "connection.json"
            connection_path.write_text(
                json.dumps({"host": "127.0.0.1", "port": 65500, "token": "unused"}),
                encoding="utf-8",
            )
            env = dict(os.environ)
            env["QGIS_MCP_CONNECTION_FILE"] = str(connection_path)
            process = subprocess.Popen(
                ["python", "-m", "codex_qgis_mcp.server"],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                time.sleep(1.0)
                self.assertIsNone(process.poll())
            finally:
                if process.stdin:
                    process.stdin.close()
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
