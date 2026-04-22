from pathlib import Path

from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMessageBox
from qgis.core import Qgis, QgsMessageLog

from .bridge_server import PLUGIN_NAME, PLUGIN_VERSION, BridgeSocketServer


class QgisMcpBridgePlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.server = None
        self.menu_title = "&QGIS MCP Bridge"
        self.runtime_dir = Path(__file__).resolve().parent / "runtime"

    def initGui(self):
        self.action = QAction(QIcon(), "QGIS MCP Bridge Status", self.iface.mainWindow())
        self.action.setObjectName("qgisMcpBridgeStatusAction")
        self.action.triggered.connect(self.show_status)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToMenu(self.menu_title, self.action)

        try:
            self.server = BridgeSocketServer(self.runtime_dir, canvas_getter=self.iface.mapCanvas)
            self.server.start()
            info = self.server.connection_payload()
            self._log(
                "Bridge listening on {host}:{port}".format(
                    host=info["host"],
                    port=info["port"],
                ),
                level=Qgis.Info,
            )
        except Exception as exc:  # pragma: no cover - guarded by manual testing
            self._log("Failed to start bridge: {0}".format(exc), level=Qgis.Critical)
            self.iface.messageBar().pushCritical(PLUGIN_NAME, "Failed to start bridge: {0}".format(exc))

    def unload(self):
        if self.server is not None:
            self.server.stop()
            self.server = None

        if self.action is not None:
            self.iface.removePluginMenu(self.menu_title, self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action.deleteLater()
            self.action = None

    def show_status(self):
        if self.server is None or not self.server.is_listening():
            QMessageBox.warning(
                self.iface.mainWindow(),
                PLUGIN_NAME,
                "Bridge is not running.",
            )
            return

        info = self.server.connection_payload()
        message = (
            "Plugin version: {plugin_version}\n"
            "QGIS version: {qgis_version}\n"
            "Host: {host}\n"
            "Port: {port}\n"
            "Session ID: {session_id}\n"
            "Connection file:\n{connection_file}"
        ).format(**info)
        QMessageBox.information(self.iface.mainWindow(), PLUGIN_NAME, message)

    def _log(self, message, level=Qgis.Info):
        QgsMessageLog.logMessage(message, PLUGIN_NAME, level)


__all__ = ["QgisMcpBridgePlugin", "PLUGIN_NAME", "PLUGIN_VERSION"]
