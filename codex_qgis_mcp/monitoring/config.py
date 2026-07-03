import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class MonitoringSettings:
    runtime_root: Path
    provider: str = "mock"
    cdse_stac_url: str = "https://stac.dataspace.copernicus.eu/v1"
    earth_search_url: str = "https://earth-search.aws.element84.com/v1"
    cdse_process_url: str = "https://sh.dataspace.copernicus.eu/api/v1/process"
    cdse_token_url: str = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
    cdse_client_id: str | None = None
    cdse_client_secret: str | None = None
    cdse_access_token: str | None = None
    algorithm_version: str = "eo-indices-scl-v1.3.0"
    max_upload_bytes: int = 100 * 1024 * 1024
    alert_threshold: float = 0.05
    alert_min_history: int = 2

    @classmethod
    def from_env(cls):
        root = Path(os.environ.get("QGIS_MONITOR_RUNTIME", "runtime/monitoring")).resolve()
        provider = os.environ.get("QGIS_MONITOR_PROVIDER", "mock").strip().lower()
        if provider not in {"mock", "cdse", "cdse_cog"}:
            raise ValueError("QGIS_MONITOR_PROVIDER must be 'mock', 'cdse', or 'cdse_cog'.")
        threshold = float(os.environ.get("QGIS_MONITOR_ALERT_THRESHOLD", "0.05"))
        min_history = int(os.environ.get("QGIS_MONITOR_ALERT_MIN_HISTORY", "2"))
        if threshold <= 0 or min_history < 1:
            raise ValueError("Alert threshold must be positive and minimum history must be at least one.")
        return cls(
            runtime_root=root,
            provider=provider,
            cdse_stac_url=os.environ.get(
                "CDSE_STAC_URL", "https://stac.dataspace.copernicus.eu/v1"
            ).rstrip("/"),
            earth_search_url=os.environ.get(
                "EARTH_SEARCH_URL", "https://earth-search.aws.element84.com/v1"
            ).rstrip("/"),
            cdse_process_url=os.environ.get(
                "CDSE_PROCESS_URL", "https://sh.dataspace.copernicus.eu/api/v1/process"
            ).rstrip("/"),
            cdse_token_url=os.environ.get(
                "CDSE_TOKEN_URL",
                "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token",
            ),
            cdse_client_id=os.environ.get("CDSE_SH_CLIENT_ID") or None,
            cdse_client_secret=os.environ.get("CDSE_SH_CLIENT_SECRET") or None,
            cdse_access_token=os.environ.get("CDSE_ACCESS_TOKEN") or None,
            alert_threshold=threshold,
            alert_min_history=min_history,
        )

    @property
    def database_path(self):
        return self.runtime_root / "monitoring.sqlite3"

    @property
    def imports_dir(self):
        return self.runtime_root / "imports"

    @property
    def assets_dir(self):
        return self.runtime_root / "cogs"

    @property
    def staging_dir(self):
        return self.runtime_root / "staging"

    def ensure_directories(self):
        for path in (self.runtime_root, self.imports_dir, self.assets_dir, self.staging_dir):
            path.mkdir(parents=True, exist_ok=True)
