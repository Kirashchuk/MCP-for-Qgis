import hashlib
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT


@dataclass(frozen=True)
class SceneDescriptor:
    provider: str
    external_id: str
    acquisition_time: str
    processing_baseline: str
    cloud_cover_catalog: float
    source_url: str
    metadata: dict

    @property
    def scene_id(self):
        return hashlib.sha256((self.provider + ":" + self.external_id).encode("utf-8")).hexdigest()[:32]


@dataclass
class SceneRaster:
    descriptor: SceneDescriptor
    bands: dict
    scl: np.ndarray
    transform: object
    crs: str


class MockSceneProvider:
    name = "mock"

    def search(self, aoi_geojson, start_date, end_date, max_cloud_cover=80.0):
        end = datetime.fromisoformat(end_date).replace(tzinfo=timezone.utc)
        start = datetime.fromisoformat(start_date).replace(tzinfo=timezone.utc)
        dates = [end - timedelta(days=20), end - timedelta(days=10), end]
        scenes = []
        for sequence, acquired in enumerate(dates):
            if acquired < start or acquired > end:
                continue
            cloud = [12.0, 28.0, 18.0][sequence]
            if cloud > max_cloud_cover:
                continue
            external_id = "MOCK_S2_L2A_{0}_{1:02d}".format(acquired.strftime("%Y%m%dT103000"), sequence)
            scenes.append(SceneDescriptor(
                provider="mock",
                external_id=external_id,
                acquisition_time=acquired.isoformat().replace("+00:00", "Z"),
                processing_baseline="MOCK-05.11",
                cloud_cover_catalog=cloud,
                source_url="mock://sentinel-2-l2a/" + external_id,
                metadata={"fixture": True, "live": False, "collection": "sentinel-2-l2a", "sequence": sequence},
            ))
        return scenes

    def load(self, descriptor, bounds_wgs84):
        transformer = Transformer.from_crs("EPSG:4326", "EPSG:32636", always_xy=True)
        minx, miny = transformer.transform(bounds_wgs84[0], bounds_wgs84[1])
        maxx, maxy = transformer.transform(bounds_wgs84[2], bounds_wgs84[3])
        padding = 30.0
        minx, miny, maxx, maxy = minx - padding, miny - padding, maxx + padding, maxy + padding
        width = max(32, int(np.ceil((maxx - minx) / 10.0)))
        height = max(32, int(np.ceil((maxy - miny) / 10.0)))
        if width > 512 or height > 512:
            raise RuntimeError(
                "Offline mock AOI exceeds the 512×512 safety limit at 10 m. Use a smaller demo field; "
                "the mock provider will not silently change spatial resolution."
            )
        x = np.linspace(0, 1, width, dtype="float32")[None, :]
        y = np.linspace(0, 1, height, dtype="float32")[:, None]
        phase = float(descriptor.metadata["sequence"])
        texture = 0.015 * np.sin((x * 9 + y * 7 + phase) * np.pi)
        red = np.broadcast_to(0.18 + 0.025 * x + texture, (height, width)).astype("float32")
        nir = np.broadcast_to(0.43 + 0.06 * y + 0.035 * phase + texture, (height, width)).astype("float32")
        green = np.broadcast_to(0.22 + 0.02 * y + texture, (height, width)).astype("float32")
        blue = np.broadcast_to(0.12 + 0.015 * x + texture, (height, width)).astype("float32")
        rededge = np.broadcast_to(0.30 + 0.03 * y + 0.02 * phase + texture, (height, width)).astype("float32")
        nirn = np.broadcast_to(nir - 0.015, (height, width)).astype("float32")
        swir = np.broadcast_to(0.27 - 0.02 * y - 0.015 * phase + texture, (height, width)).astype("float32")
        scl = np.full((height, width), 4, dtype="uint8")
        scl[:2, :] = 0
        scl[:, :2] = 0
        cloud_start = int(width * (0.58 - 0.08 * phase))
        scl[int(height * 0.15):int(height * 0.42), cloud_start:min(width, cloud_start + max(3, width // 7))] = 8
        scl[int(height * 0.42):int(height * 0.52), cloud_start:min(width, cloud_start + max(3, width // 7))] = 3
        scl[int(height * 0.05):int(height * 0.12), int(width * 0.2):int(width * 0.45)] = 10
        if phase == 1:
            scl[int(height * 0.72):int(height * 0.82), int(width * 0.1):int(width * 0.25)] = 11
        return SceneRaster(
            descriptor=descriptor,
            bands={"B02": blue, "B03": green, "B04": red, "B05": rededge, "B08": nir, "B8A": nirn, "B11": swir},
            scl=scl,
            transform=from_origin(minx, maxy, (maxx - minx) / width, (maxy - miny) / height),
            crs="EPSG:32636",
        )


class CdseStacProvider:
    name = "cdse"

    SPECTRAL_BANDS = ("B02", "B03", "B04", "B05", "B08", "B8A", "B11")

    def __init__(
        self,
        base_url,
        process_url="https://sh.dataspace.copernicus.eu/api/v1/process",
        token_url="https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token",
        client_id=None,
        client_secret=None,
        access_token=None,
        timeout=90.0,
        transport=None,
    ):
        self.base_url = base_url.rstrip("/")
        self.process_url = process_url
        self.token_url = token_url
        self.client_id = client_id
        self.client_secret = client_secret
        self.access_token = access_token
        self.timeout = timeout
        self.transport = transport
        self._token = None
        self._token_expires_at = 0.0

    def search(self, aoi_geojson, start_date, end_date, max_cloud_cover=80.0):
        payload = {
            "collections": ["sentinel-2-l2a"],
            "intersects": aoi_geojson,
            "datetime": "{0}T00:00:00Z/{1}T23:59:59Z".format(start_date, end_date),
            "query": {"eo:cloud_cover": {"lte": max_cloud_cover}},
            "sortby": [{"field": "datetime", "direction": "asc"}],
            "limit": 100,
        }
        with httpx.Client(timeout=self.timeout, follow_redirects=True, transport=self.transport) as client:
            for attempt in range(4):
                response = client.post(self.base_url + "/search", json=payload)
                if response.status_code not in {429, 500, 502, 503, 504}:
                    response.raise_for_status()
                    break
                if attempt == 3:
                    response.raise_for_status()
                retry_after = response.headers.get("Retry-After")
                delay = min(30.0, float(retry_after)) if retry_after and retry_after.isdigit() else min(8.0, 2.0 ** attempt)
                time.sleep(delay)
            try:
                response_payload = response.json()
            except ValueError as exc:
                raise RuntimeError(
                    "CDSE STAC returned a non-JSON response (HTTP {0}, content-type {1}). "
                    "The catalogue or its request firewall may be temporarily unavailable.".format(
                        response.status_code, response.headers.get("content-type", "unknown")
                    )
                ) from exc
            features = response_payload.get("features", [])
        scenes = []
        for feature in features:
            properties = feature.get("properties", {})
            links = feature.get("links", [])
            self_url = next((link.get("href") for link in links if link.get("rel") == "self"), self.base_url)
            acquisition_time = properties.get("datetime") or properties.get("start_datetime")
            if not acquisition_time:
                raise RuntimeError("CDSE STAC item is missing an acquisition timestamp: " + str(feature.get("id")))
            baseline = str(properties.get("processing:version") or properties.get("s2:processing_baseline") or "unknown")
            if baseline == "unknown":
                match = re.search(r"_N(\d{4})_", str(feature.get("id", "")))
                if match:
                    baseline = match.group(1)[:2] + "." + match.group(1)[2:]
            scenes.append(SceneDescriptor(
                provider="cdse",
                external_id=str(feature["id"]),
                acquisition_time=acquisition_time,
                processing_baseline=baseline,
                cloud_cover_catalog=float(properties.get("eo:cloud_cover") or 0.0),
                source_url=self_url,
                metadata={"fixture": False, "live": True, "collection": feature.get("collection"), "stac": feature},
            ))
        return scenes

    def load(self, descriptor, bounds_wgs84):
        token = self._get_token()
        target_crs, projected_bounds, width, height = self._target_grid(bounds_wgs84)
        spectral_payload = self._process_payload(
            descriptor, projected_bounds, target_crs, width, height, self.SPECTRAL_BANDS, "FLOAT32", "BILINEAR"
        )
        scl_payload = self._process_payload(
            descriptor, projected_bounds, target_crs, width, height, ("SCL",), "UINT8", "NEAREST"
        )
        spectral_bytes = self._process_request(spectral_payload, token)
        scl_bytes = self._process_request(scl_payload, token)
        with rasterio.MemoryFile(spectral_bytes) as memory:
            with memory.open() as dataset:
                if dataset.count != len(self.SPECTRAL_BANDS):
                    raise RuntimeError("CDSE spectral response has an unexpected band count.")
                bands = {
                    name: dataset.read(position + 1).astype("float32")
                    for position, name in enumerate(self.SPECTRAL_BANDS)
                }
                transform, crs, grid_shape = dataset.transform, dataset.crs.to_string(), dataset.shape
        with rasterio.MemoryFile(scl_bytes) as memory:
            with memory.open() as dataset:
                scl = dataset.read(1).astype("uint8")
                if dataset.shape != grid_shape or dataset.transform != transform or dataset.crs.to_string() != crs:
                    raise RuntimeError("CDSE SCL and spectral responses are not aligned to the same grid.")
        return SceneRaster(
            descriptor=descriptor,
            bands=bands,
            scl=scl,
            transform=transform,
            crs=crs,
        )

    def _get_token(self):
        if self.access_token:
            return self.access_token
        now = time.time()
        if self._token and now < self._token_expires_at - 60:
            return self._token
        if not self.client_id or not self.client_secret:
            raise RuntimeError(
                "CDSE raster processing requires CDSE_SH_CLIENT_ID and CDSE_SH_CLIENT_SECRET. "
                "Create a machine-to-machine OAuth client in the CDSE Sentinel Hub dashboard; "
                "catalogue discovery alone does not grant pixel access."
            )
        with httpx.Client(timeout=self.timeout, follow_redirects=True, transport=self.transport) as client:
            for attempt in range(4):
                response = client.post(self.token_url, data={
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                })
                if response.status_code not in {429, 500, 502, 503, 504}:
                    response.raise_for_status()
                    break
                if attempt == 3:
                    response.raise_for_status()
                retry_after = response.headers.get("Retry-After")
                delay = min(30.0, float(retry_after)) if retry_after and retry_after.isdigit() else min(8.0, 2.0 ** attempt)
                time.sleep(delay)
            payload = response.json()
        token = payload.get("access_token")
        if not token:
            raise RuntimeError("CDSE token response did not contain access_token.")
        self._token = token
        self._token_expires_at = now + max(60, int(payload.get("expires_in", 3600)))
        return token

    def _target_grid(self, bounds_wgs84):
        center_lon = (bounds_wgs84[0] + bounds_wgs84[2]) / 2.0
        center_lat = (bounds_wgs84[1] + bounds_wgs84[3]) / 2.0
        zone = max(1, min(60, int((center_lon + 180.0) // 6.0) + 1))
        epsg = (32600 if center_lat >= 0 else 32700) + zone
        crs = "EPSG:{0}".format(epsg)
        transformer = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
        minx, miny = transformer.transform(bounds_wgs84[0], bounds_wgs84[1])
        maxx, maxy = transformer.transform(bounds_wgs84[2], bounds_wgs84[3])
        padding = 20.0
        minx, miny, maxx, maxy = minx - padding, miny - padding, maxx + padding, maxy + padding
        width = max(1, int(math.ceil((maxx - minx) / 10.0)))
        height = max(1, int(math.ceil((maxy - miny) / 10.0)))
        if width * height > 16_000_000:
            raise RuntimeError("AOI exceeds the 16 million pixel safety limit for one synchronous CDSE request.")
        return crs, (minx, miny, minx + width * 10.0, miny + height * 10.0), width, height

    def _process_payload(self, descriptor, bounds, crs, width, height, bands, sample_type, resampling):
        acquired = datetime.fromisoformat(descriptor.acquisition_time.replace("Z", "+00:00"))
        start = (acquired - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
        end = (acquired + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
        band_json = ",".join('"{0}"'.format(name) for name in bands)
        values = ",".join("sample.{0}".format(name) for name in bands)
        unit_clause = ',units:"REFLECTANCE"' if sample_type == "FLOAT32" else ""
        evalscript = (
            "//VERSION=3\nfunction setup(){return {input:[{bands:[" + band_json + "]" + unit_clause + "}],"
            "output:{bands:" + str(len(bands)) + ",sampleType:\"" + sample_type + "\"}};}"
            "function evaluatePixel(sample){return [" + values + "]; }"
        )
        epsg = crs.split(":", 1)[1]
        return {
            "input": {"bounds": {
                "bbox": list(bounds),
                "properties": {"crs": "http://www.opengis.net/def/crs/EPSG/0/{0}".format(epsg)},
            }, "data": [{
                "type": "sentinel-2-l2a",
                "dataFilter": {"timeRange": {"from": start, "to": end}, "mosaickingOrder": "mostRecent"},
                "processing": {"upsampling": resampling, "downsampling": resampling, "harmonizeValues": True},
            }]},
            "output": {"width": width, "height": height, "responses": [{
                "identifier": "default", "format": {"type": "image/tiff"}
            }]},
            "evalscript": evalscript,
        }

    def _process_request(self, payload, token):
        headers = {"Authorization": "Bearer " + token, "Accept": "image/tiff"}
        with httpx.Client(timeout=self.timeout, follow_redirects=True, transport=self.transport) as client:
            for attempt in range(4):
                response = client.post(self.process_url, json=payload, headers=headers)
                if response.status_code not in {429, 500, 502, 503, 504}:
                    response.raise_for_status()
                    return response.content
                if attempt == 3:
                    response.raise_for_status()
                retry_after = response.headers.get("Retry-After")
                delay = min(30.0, float(retry_after)) if retry_after and retry_after.isdigit() else min(8.0, 2.0 ** attempt)
                time.sleep(delay)
        raise RuntimeError("CDSE Process API request exhausted retries.")


class CdsePublicCogProvider(CdseStacProvider):
    """Official CDSE discovery with credentialless Sentinel-2 COG pixels.

    CDSE remains the authoritative catalogue. Pixel assets are accepted only
    when an Earth Search item has an exact ``s2:product_uri`` match to the
    CDSE product and every asset URL is under the allowlisted AWS bucket.
    """

    name = "cdse_cog"
    EARTH_ASSETS = {
        "B02": "blue",
        "B03": "green",
        "B04": "red",
        "B05": "rededge1",
        "B08": "nir",
        "B8A": "nir08",
        "B11": "swir16",
        "SCL": "scl",
    }

    def __init__(
        self,
        base_url,
        earth_search_url="https://earth-search.aws.element84.com/v1",
        timeout=90.0,
        transport=None,
        allowed_asset_prefixes=None,
    ):
        super().__init__(base_url, timeout=timeout, transport=transport)
        self.earth_search_url = earth_search_url.rstrip("/")
        self.allowed_asset_prefixes = tuple(allowed_asset_prefixes or (
            "https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs/",
        ))
        self.search_report = {}

    def search(self, aoi_geojson, start_date, end_date, max_cloud_cover=80.0):
        cdse_scenes = super().search(aoi_geojson, start_date, end_date, max_cloud_cover)
        earth_payload = {
            "collections": ["sentinel-2-l2a"],
            "intersects": aoi_geojson,
            "datetime": "{0}T00:00:00Z/{1}T23:59:59Z".format(start_date, end_date),
            "query": {"eo:cloud_cover": {"lte": max_cloud_cover}},
            "limit": 100,
        }
        with httpx.Client(timeout=self.timeout, follow_redirects=True, transport=self.transport) as client:
            earth_features = self._post_search(client, self.earth_search_url + "/search", earth_payload)
        earth_by_product = {}
        for feature in earth_features:
            product_uri = str(feature.get("properties", {}).get("s2:product_uri") or "")
            if product_uri.endswith(".SAFE"):
                product_uri = product_uri[:-5]
            if product_uri:
                earth_by_product[product_uri] = feature

        matched = []
        unmatched = []
        for scene in cdse_scenes:
            earth_item = earth_by_product.get(scene.external_id)
            if earth_item is None:
                unmatched.append(scene.external_id)
                continue
            asset_provenance = self._validated_assets(earth_item)
            earth_self = next((
                link.get("href") for link in earth_item.get("links", []) if link.get("rel") == "self"
            ), self.earth_search_url)
            matched.append(SceneDescriptor(
                provider=self.name,
                external_id=scene.external_id,
                acquisition_time=scene.acquisition_time,
                processing_baseline=scene.processing_baseline,
                cloud_cover_catalog=scene.cloud_cover_catalog,
                source_url=scene.source_url,
                metadata={
                    "fixture": False,
                    "live": True,
                    "collection": "sentinel-2-l2a",
                    "cdse_stac_item": scene.source_url,
                    "earth_search_item": earth_self,
                    "earth_search_id": earth_item.get("id"),
                    "spectral_harmonization": "Sentinel Hub parity: scale+offset, then clamp negative reflectance to zero",
                    "harmonize_values": True,
                    "asset_provenance": asset_provenance,
                },
            ))
        mosaic_scenes = self._mosaic_scenes(matched)
        self.search_report = {
            "cdse_scene_count": len(cdse_scenes),
            "public_cog_match_count": len(matched),
            "mosaic_scene_count": len(mosaic_scenes),
            "unmatched_cdse_products": unmatched,
            "matching_policy": "Exact CDSE product id == Earth Search s2:product_uri without .SAFE",
        }
        return mosaic_scenes

    def load(self, descriptor, bounds_wgs84):
        target_crs, projected_bounds, width, height = self._target_grid(bounds_wgs84)
        transform = from_origin(projected_bounds[0], projected_bounds[3], 10.0, 10.0)
        tile_records = descriptor.metadata.get("mosaic_tiles") or [{
            "external_id": descriptor.external_id,
            "asset_provenance": descriptor.metadata.get("asset_provenance") or {},
        }]
        bands = {}
        for band_name in self.SPECTRAL_BANDS:
            mosaic = np.full((height, width), np.nan, dtype="float32")
            for tile in tile_records:
                values = self._read_asset(
                    tile["asset_provenance"][band_name], target_crs, transform, width, height,
                    Resampling.bilinear, spectral=True,
                )
                fill = ~np.isfinite(mosaic) & np.isfinite(values)
                mosaic[fill] = values[fill]
            bands[band_name] = mosaic
        scl = np.zeros((height, width), dtype="uint8")
        for tile in tile_records:
            values = self._read_asset(
                tile["asset_provenance"]["SCL"], target_crs, transform, width, height,
                Resampling.nearest, spectral=False,
            ).astype("uint8")
            fill = (scl == 0) & (values != 0)
            scl[fill] = values[fill]
        return SceneRaster(
            descriptor=descriptor,
            bands=bands,
            scl=scl,
            transform=transform,
            crs=target_crs,
        )

    def _mosaic_scenes(self, scenes):
        grouped = {}
        for scene in scenes:
            key = (scene.acquisition_time, scene.processing_baseline)
            grouped.setdefault(key, []).append(scene)
        output = []
        for (acquisition_time, baseline), group in sorted(grouped.items()):
            group = sorted(group, key=lambda item: item.external_id)
            if len(group) == 1:
                output.append(group[0])
                continue
            product_ids = [item.external_id for item in group]
            digest = hashlib.sha256("|".join(product_ids).encode("utf-8")).hexdigest()[:12]
            compact_time = re.sub(r"[^0-9]", "", acquisition_time)[:14]
            tiles = [{
                "external_id": item.external_id,
                "source_url": item.source_url,
                "cdse_stac_item": item.metadata.get("cdse_stac_item"),
                "earth_search_item": item.metadata.get("earth_search_item"),
                "earth_search_id": item.metadata.get("earth_search_id"),
                "asset_provenance": item.metadata.get("asset_provenance") or {},
            } for item in group]
            output.append(SceneDescriptor(
                provider=self.name,
                external_id="S2_MOSAIC_{0}_{1}".format(compact_time, digest),
                acquisition_time=acquisition_time,
                processing_baseline=baseline,
                cloud_cover_catalog=max(item.cloud_cover_catalog for item in group),
                source_url=group[0].source_url,
                metadata={
                    "fixture": False,
                    "live": True,
                    "collection": "sentinel-2-l2a",
                    "mosaic": True,
                    "mosaic_policy": "same acquisition time and processing baseline; first valid pixel by sorted product id",
                    "cdse_product_ids": product_ids,
                    "mosaic_tiles": tiles,
                    "spectral_harmonization": "Sentinel Hub parity: scale+offset, then clamp negative reflectance to zero",
                    "harmonize_values": True,
                },
            ))
        return output

    def _post_search(self, client, url, payload):
        for attempt in range(4):
            response = client.post(url, json=payload)
            if response.status_code not in {429, 500, 502, 503, 504}:
                response.raise_for_status()
                try:
                    response_payload = response.json()
                except ValueError as exc:
                    raise RuntimeError(
                        "Earth Search returned a non-JSON response (HTTP {0}, content-type {1}).".format(
                            response.status_code, response.headers.get("content-type", "unknown")
                        )
                    ) from exc
                return response_payload.get("features", [])
            if attempt == 3:
                response.raise_for_status()
            retry_after = response.headers.get("Retry-After")
            delay = min(30.0, float(retry_after)) if retry_after and retry_after.isdigit() else min(8.0, 2.0 ** attempt)
            time.sleep(delay)
        raise RuntimeError("Earth Search request exhausted retries.")

    def _validated_assets(self, earth_item):
        item_assets = earth_item.get("assets", {})
        validated = {}
        for band_name, asset_key in self.EARTH_ASSETS.items():
            asset = item_assets.get(asset_key)
            if not asset or not asset.get("href"):
                raise RuntimeError("Earth Search item is missing required asset: " + asset_key)
            href = str(asset["href"])
            if not any(href.startswith(prefix) for prefix in self.allowed_asset_prefixes):
                raise RuntimeError("Earth Search asset URL is outside the allowlisted COG origin: " + href)
            raster_band = (asset.get("raster:bands") or [{}])[0]
            validated[band_name] = {
                "href": href,
                "earth_asset_key": asset_key,
                "gsd": asset.get("gsd") or raster_band.get("spatial_resolution"),
                "scale": float(raster_band.get("scale", 1.0)),
                "offset": float(raster_band.get("offset", 0.0)),
                "nodata": raster_band.get("nodata", 0),
            }
        return validated

    def _read_asset(self, asset, target_crs, transform, width, height, resampling, spectral):
        last_error = None
        for attempt in range(3):
            try:
                with rasterio.Env(
                    GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
                    GDAL_HTTP_MULTIRANGE="YES",
                    GDAL_HTTP_MERGE_CONSECUTIVE_RANGES="YES",
                    VSI_CACHE="TRUE",
                    CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif",
                ):
                    with rasterio.open(asset["href"]) as source:
                        nodata = source.nodata if source.nodata is not None else asset.get("nodata", 0)
                        with WarpedVRT(
                            source,
                            crs=target_crs,
                            transform=transform,
                            width=width,
                            height=height,
                            resampling=resampling,
                            src_nodata=nodata,
                            nodata=nodata,
                        ) as vrt:
                            values = vrt.read(1, masked=True)
                if not spectral:
                    return values.filled(0).astype("uint8")
                scaled = values.astype("float32") * float(asset.get("scale", 1.0)) + float(asset.get("offset", 0.0))
                # Sentinel Hub's documented default for REFLECTANCE is
                # harmonizeValues=true: negative reflectance is clamped to 0.
                # Keep NaN/NoData masked while matching that deterministic
                # behavior for the credentialless COG path.
                harmonized = np.maximum(scaled.filled(np.nan), 0.0)
                return np.asarray(harmonized, dtype="float32")
            except (OSError, rasterio.errors.RasterioError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(2.0 ** attempt)
        raise RuntimeError("Unable to read public Sentinel-2 COG asset after retries: {0}".format(last_error))
