import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from urllib.request import urlopen


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class PreviewEntrypointTests(unittest.TestCase):
    def test_preview_server_starts_and_serves_healthz(self):
        repo_root = Path(__file__).resolve().parents[2]
        port = _free_port()
        with tempfile.TemporaryDirectory(prefix="preview_entrypoint_") as temp_dir:
            env = os.environ.copy()
            env["QGIS_MCP_SNAPSHOT_DB"] = str(Path(temp_dir) / "snapshots.sqlite3")
            process = subprocess.Popen(
                ["python", "-m", "codex_qgis_mcp.preview_server", "--host", "127.0.0.1", "--port", str(port)],
                cwd=repo_root,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                deadline = time.time() + 15
                last_error = None
                while time.time() < deadline:
                    try:
                        with urlopen("http://127.0.0.1:{0}/healthz".format(port), timeout=1.5) as response:
                            payload = response.read().decode("utf-8")
                            self.assertIn('"ok":true', payload.replace(" ", ""))
                            return
                    except Exception as exc:
                        last_error = exc
                        time.sleep(0.25)
                self.fail("Preview server did not start: {0}".format(last_error))
            finally:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
