import json
import os
import socket
import uuid
from dataclasses import dataclass
from pathlib import Path


def default_connection_file():
    appdata = os.environ.get("APPDATA")
    if appdata:
        root = Path(appdata)
    else:
        root = Path.home() / "AppData" / "Roaming"
    return root / "QGIS" / "QGIS3" / "profiles" / "default" / "python" / "plugins" / "qgis_mcp_bridge" / "runtime" / "connection.json"


@dataclass(frozen=True)
class ConnectionInfo:
    host: str
    port: int
    token: str
    session_id: str | None = None
    qgis_version: str | None = None
    plugin_version: str | None = None
    started_at: str | None = None


class BridgeProtocolError(RuntimeError):
    pass


class QgisBridgeError(RuntimeError):
    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class BridgeClient:
    def __init__(self, connection_path=None, timeout=20.0):
        raw_path = connection_path or os.environ.get("QGIS_MCP_CONNECTION_FILE") or default_connection_file()
        self.connection_path = Path(raw_path)
        self.timeout = float(timeout)

    def load_connection_info(self):
        if not self.connection_path.exists():
            raise FileNotFoundError(
                "QGIS bridge connection file not found: {0}. Start QGIS and enable the QGIS MCP Bridge plugin.".format(
                    self.connection_path
                )
            )
        with self.connection_path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        required = ("host", "port", "token")
        missing = [key for key in required if key not in payload]
        if missing:
            raise BridgeProtocolError("Connection file is missing required keys: {0}".format(", ".join(missing)))
        return ConnectionInfo(
            host=str(payload["host"]),
            port=int(payload["port"]),
            token=str(payload["token"]),
            session_id=payload.get("session_id"),
            qgis_version=payload.get("qgis_version"),
            plugin_version=payload.get("plugin_version"),
            started_at=payload.get("started_at"),
        )

    def call(self, method, params=None):
        info = self.load_connection_info()
        request_id = uuid.uuid4().hex
        payload = {
            "id": request_id,
            "token": info.token,
            "method": method,
            "params": params or {},
        }
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")

        try:
            with socket.create_connection((info.host, info.port), timeout=self.timeout) as sock:
                sock.settimeout(self.timeout)
                sock.sendall(data)
                line = self._readline(sock)
        except OSError as exc:
            raise BridgeProtocolError(
                "Failed to reach the live QGIS bridge at {0}:{1}: {2}".format(info.host, info.port, exc)
            ) from exc

        try:
            response = json.loads(line.decode("utf-8"))
        except Exception as exc:
            raise BridgeProtocolError("Bridge returned invalid JSON: {0}".format(exc)) from exc

        if response.get("id") != request_id:
            raise BridgeProtocolError("Bridge response id does not match request id.")

        if response.get("ok") is True:
            return response.get("result")

        error = response.get("error") or {}
        raise QgisBridgeError(
            code=error.get("code", "unknown_error"),
            message=error.get("message", "Unknown bridge error."),
            details=error.get("details", {}),
        )

    def _readline(self, sock, max_bytes=8 * 1024 * 1024):
        chunks = bytearray()
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.extend(chunk)
            if b"\n" in chunk:
                line, _, _ = chunks.partition(b"\n")
                return bytes(line)
            if len(chunks) > max_bytes:
                raise BridgeProtocolError("Bridge response exceeded size limit.")
        raise BridgeProtocolError("Bridge closed the socket without sending a newline-terminated response.")


__all__ = [
    "BridgeClient",
    "BridgeProtocolError",
    "ConnectionInfo",
    "QgisBridgeError",
    "default_connection_file",
]

