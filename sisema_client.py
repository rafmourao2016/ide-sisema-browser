"""HTTP/OGC client for IDE-Sisema Minas Gerais and municipality/location services."""

from __future__ import annotations

import html
import http.client
import json
import logging
import os
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

_LOGGER = logging.getLogger(__name__)

DEFAULT_CRS = "EPSG:4674"
MG_EXTENT = (-51.05, -22.93, -39.85, -14.23)

API_LAYERS_URL = "https://visualizador.idesisema.meioambiente.mg.gov.br/api/layers"
GEOSERVER_WMS_URL = "https://geoserver.meioambiente.mg.gov.br/IDE/wms"
GEOSERVER_WFS_URL = "https://geoserver.meioambiente.mg.gov.br/wfs"
GEOSERVER_CAPS_URL = "https://geoserver.meioambiente.mg.gov.br/ows?service=WMS&request=GetCapabilities"
ARCGIS_REVERSE_GEOCODE_URL = (
    "https://geocode.arcgis.com/arcgis/rest/services/World/GeocodeServer/reverseGeocode"
)

TOPO_XYZ_URI = (
    "type=xyz&url=https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Topo_Map/MapServer/tile/%7Bz%7D/%7By%7D/%7Bx%7D&zmax=19&zmin=0"
)
STREETS_XYZ_URI = (
    "type=xyz&url=https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Street_Map/MapServer/tile/%7Bz%7D/%7By%7D/%7Bx%7D&zmax=19&zmin=0"
)
ESRI_SAT_XYZ_URI = (
    "type=xyz&url=https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/tile/%7Bz%7D/%7By%7D/%7Bx%7D&zmax=19&zmin=0"
)

_USER_AGENT = "QGIS-IDE-Sisema-Browser/1.0"
_MUNICIPALITIES_MEM_CACHE: List[Dict[str, str]] = []


@dataclass
class SisemaLayer:
    """Represents a layer entry from the IDE-Sisema /api/layers catalog."""

    id: int
    display_name: str
    group: str
    subgroup: str
    wms_name: str = ""
    wms_url: str = ""
    default_style: str = ""
    wfs_typename: str = ""
    wfs_url: str = ""
    fields: List[str] = field(default_factory=list)
    metadata_url: str = ""
    geotiff_url: str = ""

    @property
    def full_wfs_typename(self) -> str:
        name = (self.wfs_typename or self.wms_name or "").strip()
        if not name:
            return ""
        if ":" in name:
            return name
        return f"IDE:{name}"

    @property
    def has_wms(self) -> bool:
        return bool(self.wms_name and self.wms_url)

    @property
    def has_wfs(self) -> bool:
        return bool(self.wfs_typename or self.wms_name)

    @property
    def has_geotiff(self) -> bool:
        return bool(self.geotiff_url)

    @property
    def services_label(self) -> str:
        parts = []
        if self.has_wms:
            parts.append("WMS")
        if self.has_wfs:
            parts.append("WFS")
        if self.has_geotiff:
            parts.append("GeoTIFF")
        return " / ".join(parts) if parts else "-"


@dataclass
class LocationResult:
    """Represents a Minas Gerais municipality or reverse-geocoded point."""

    label: str
    municipality: str
    geocodigo: str = ""
    bacia_ch: str = ""
    bacia_federal: str = ""
    urga: str = ""
    lon: float = 0.0
    lat: float = 0.0
    bbox: Optional[Tuple[float, float, float, float]] = None
    geometry: Optional[dict] = None


def _validate_https_url(url: str) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise ValueError(f"URL HTTPS inválida: {url}")
    return parsed


def _https_get_qgis(url: str, timeout: int = 20) -> Optional[Tuple[int, bytes]]:
    """Fetch HTTPS URL using QGIS native QgsBlockingNetworkRequest on the main Qt thread."""
    try:
        from qgis.PyQt.QtCore import QThread, QUrl
        from qgis.PyQt.QtNetwork import QNetworkRequest
        from qgis.core import QgsApplication, QgsBlockingNetworkRequest
    except ImportError:
        return None

    app = QgsApplication.instance()
    if app is None or QThread.currentThread() != app.thread():
        return None

    req = QNetworkRequest(QUrl(url))
    req.setRawHeader(b"User-Agent", _USER_AGENT.encode("ascii"))
    if hasattr(req, "setTransferTimeout"):
        req.setTransferTimeout(int(timeout * 1000))
    blocker = QgsBlockingNetworkRequest()
    err = blocker.get(req, forceRefresh=True)
    reply = blocker.reply()
    status = int(reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0)
    if err != QgsBlockingNetworkRequest.ErrorCode.NoError:
        if status >= 400:
            return status, bytes(reply.content())
        raise RuntimeError(blocker.errorMessage() or f"Erro de rede QGIS ({int(err)})")
    return status or 200, bytes(reply.content())


def _https_get_stdlib(url: str, timeout: int = 20, max_redirects: int = 3) -> Tuple[int, bytes]:
    """Fetch HTTPS URL using stdlib http.client.HTTPSConnection (strictly HTTPS)."""
    current = url
    for _ in range(max_redirects + 1):
        parsed = _validate_https_url(current)
        host = parsed.hostname or ""
        port = parsed.port or 443
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        conn = http.client.HTTPSConnection(host, port=port, timeout=timeout)
        try:
            conn.request("GET", path, headers={"User-Agent": _USER_AGENT})
            resp = conn.getresponse()
            body = resp.read()
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                if not loc:
                    return resp.status, body
                current = urllib.parse.urljoin(current, loc)
                continue
            return resp.status, body
        finally:
            conn.close()
    raise RuntimeError("Muitos redirecionamentos HTTPS.")


def _http_get_response(url: str, timeout: int = 20) -> Tuple[int, bytes]:
    """Perform an HTTPS GET returning (status_code, raw_bytes)."""
    _validate_https_url(url)
    qgis_res = _https_get_qgis(url, timeout=timeout)
    if qgis_res is not None:
        return qgis_res
    return _https_get_stdlib(url, timeout=timeout)


def _http_get_bytes(url: str, timeout: int = 20) -> bytes:
    """Perform an HTTPS GET returning raw bytes."""
    status, body = _http_get_response(url, timeout=timeout)
    if status >= 400:
        raise RuntimeError(f"HTTP {status} ao acessar {url}")
    return body


def _decode_json_bytes(raw: bytes) -> object:
    """Decode JSON bytes strictly as UTF-8 first."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1", errors="replace")
    return json.loads(text)


def _norm_text(text: str) -> str:
    return "".join(
        ch
        for ch in unicodedata.normalize("NFD", (text or "").lower())
        if unicodedata.category(ch) != "Mn"
    )


def _extract_wfs_info(raw_wfs_url: str, wms_layer: str) -> Tuple[str, str]:
    """Extract (base_wfs_url, typename) from IDE-Sisema wfsurl field."""
    raw = (raw_wfs_url or "").strip()
    if not raw:
        return GEOSERVER_WFS_URL, wms_layer
    parsed = urllib.parse.urlparse(raw)
    base_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}" if parsed.netloc else GEOSERVER_WFS_URL
    qs = urllib.parse.parse_qs(parsed.query)
    typename = ""
    for key in ("typeNames", "typeName", "typename", "typenames"):
        vals = qs.get(key)
        if vals and vals[0]:
            typename = vals[0].strip()
            break
    if not typename:
        typename = wms_layer
    return base_url, typename


def _parse_catalog_payload(payload: object) -> List[SisemaLayer]:
    if not isinstance(payload, dict):
        return []
    raw_items = payload.get("data") or []
    layers: List[SisemaLayer] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        wms_layer = str(item.get("wmslayer") or "").strip()
        wms_url = str(item.get("wmsurl") or "").strip()
        wfs_base, wfs_typename = _extract_wfs_info(str(item.get("wfsurl") or ""), wms_layer)

        default_style = ""
        for sym in item.get("symbollist") or []:
            if isinstance(sym, dict):
                if sym.get("default") and sym.get("sldname"):
                    default_style = str(sym.get("sldname"))
                    break
                if not default_style and sym.get("sldname"):
                    default_style = str(sym.get("sldname"))

        fields = [
            str(f.get("name"))
            for f in (item.get("fields") or [])
            if isinstance(f, dict) and f.get("name") and str(f.get("name")).lower() not in ("wkb_geometry", "geom", "the_geom")
        ]

        geotiff_url = ""
        for dl in item.get("downloads") or []:
            if not isinstance(dl, dict):
                continue
            if str(dl.get("type") or "").lower() == "geotiff":
                dl_url = str(dl.get("url") or "").strip()
                if dl_url.lower().startswith("https://"):
                    geotiff_url = dl_url
                    break

        layer = SisemaLayer(
            id=int(item.get("id") or 0),
            display_name=str(item.get("name") or wms_layer or "Sem nome"),
            group=str(item.get("group") or "Outros"),
            subgroup=str(item.get("subgroup") or ""),
            wms_name=wms_layer,
            wms_url=wms_url,
            default_style=default_style,
            wfs_typename=wfs_typename,
            wfs_url=wfs_base,
            fields=fields,
            metadata_url=str(item.get("metadataurl") or ""),
            geotiff_url=geotiff_url,
        )
        if layer.has_wms or layer.has_wfs or layer.has_geotiff:
            layers.append(layer)
    return layers


def fetch_catalog(
    cache_path: Optional[str] = None,
    force_refresh: bool = False,
    timeout: int = 30,
) -> Tuple[List[SisemaLayer], str]:
    """Fetch IDE-Sisema layer catalog from /api/layers with local JSON cache fallback."""
    if not force_refresh and cache_path and os.path.isfile(cache_path):
        try:
            with open(cache_path, "rb") as fh:
                payload = _decode_json_bytes(fh.read())
            layers = _parse_catalog_payload(payload)
            if layers:
                return layers, "cache"
        except (OSError, ValueError) as exc:
            _LOGGER.debug("Cache read skipped: %s", exc)

    try:
        raw = _http_get_bytes(API_LAYERS_URL, timeout=timeout)
        payload = _decode_json_bytes(raw)
        layers = _parse_catalog_payload(payload)
        if not layers:
            raise ValueError("Resposta vazia da API IDE-Sisema (/api/layers).")
        if cache_path:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            tmp_path = f"{cache_path}.tmp"
            with open(tmp_path, "wb") as fh:
                fh.write(raw)
            os.replace(tmp_path, cache_path)
        return layers, "online"
    except Exception:
        if cache_path and os.path.isfile(cache_path):
            with open(cache_path, "rb") as fh:
                payload = _decode_json_bytes(fh.read())
            layers = _parse_catalog_payload(payload)
            if layers:
                return layers, "cache_fallback"
        raise


def check_service_health(timeout: int = 8) -> Tuple[bool, str]:
    """Check whether IDE-Sisema GeoServer WMS GetCapabilities responds with HTTP 200."""
    try:
        status, _ = _http_get_response(GEOSERVER_CAPS_URL, timeout=timeout)
        if 200 <= status < 300:
            return True, f"Online (HTTP {status})"
        return False, f"Indisponível (HTTP {status})"
    except Exception as exc:
        return False, f"Indisponível ({type(exc).__name__})"


def _iter_coords(coords) -> List[Tuple[float, float]]:
    if not isinstance(coords, (list, tuple)) or not coords:
        return []
    if isinstance(coords[0], (int, float)) and len(coords) >= 2:
        return [(float(coords[0]), float(coords[1]))]
    out: List[Tuple[float, float]] = []
    for item in coords:
        out.extend(_iter_coords(item))
    return out


def _ensure_municipalities_index(timeout: int = 20) -> List[Dict[str, str]]:
    """Fetch lightweight list of all 853 MG municipalities (no geometry) and keep in memory."""
    if _MUNICIPALITIES_MEM_CACHE:
        return _MUNICIPALITIES_MEM_CACHE

    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": "IDE:ide_1108_mg_municipios_ch_pol",
        "propertyName": "geocodigo,nome,sigla_ch,bacia_fede,nomeurga",
        "outputFormat": "application/json",
        "count": "2000",
    }
    url = f"{GEOSERVER_WFS_URL}?{urllib.parse.urlencode(params)}"
    raw = _http_get_bytes(url, timeout=timeout)
    payload = _decode_json_bytes(raw)
    if not isinstance(payload, dict):
        return []

    rows_by_code: Dict[str, Dict[str, str]] = {}
    for feat in payload.get("features") or []:
        props = feat.get("properties") or {}
        nome = str(props.get("nome") or "").strip()
        geocodigo = str(props.get("geocodigo") or "").strip()
        if not nome or not geocodigo:
            continue
        sigla_ch = str(props.get("sigla_ch") or "").strip()
        if geocodigo in rows_by_code:
            existing_ch = rows_by_code[geocodigo]["sigla_ch"]
            if sigla_ch and sigla_ch not in existing_ch.split("/"):
                rows_by_code[geocodigo]["sigla_ch"] = f"{existing_ch}/{sigla_ch}" if existing_ch else sigla_ch
            continue
        rows_by_code[geocodigo] = {
            "nome": nome,
            "norm": _norm_text(nome),
            "geocodigo": geocodigo,
            "sigla_ch": sigla_ch,
            "bacia_fede": str(props.get("bacia_fede") or "").strip(),
            "nomeurga": str(props.get("nomeurga") or "").strip(),
        }
    rows = sorted(rows_by_code.values(), key=lambda r: r["nome"])
    _MUNICIPALITIES_MEM_CACHE.extend(rows)
    return _MUNICIPALITIES_MEM_CACHE


def fetch_municipality_geometry(geocodigo: str, timeout: int = 15) -> Optional[dict]:
    """Fetch full polygon geometry and bbox for a single MG municipality by geocodigo."""
    code = str(geocodigo or "").strip()
    if not code:
        return None
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": "IDE:ide_1108_mg_municipios_ch_pol",
        "CQL_FILTER": f"geocodigo='{code}'",
        "outputFormat": "application/json",
        "srsName": DEFAULT_CRS,
        "count": "1",
    }
    url = f"{GEOSERVER_WFS_URL}?{urllib.parse.urlencode(params)}"
    raw = _http_get_bytes(url, timeout=timeout)
    payload = _decode_json_bytes(raw)
    if not isinstance(payload, dict):
        return None
    features = payload.get("features") or []
    if not features:
        return None
    geom = features[0].get("geometry") or {}
    pts = _iter_coords(geom.get("coordinates"))
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    return {
        "geometry": geom,
        "bbox": (minx, miny, maxx, maxy),
        "lon": (minx + maxx) / 2.0,
        "lat": (miny + maxy) / 2.0,
    }


def search_municipality(query: str, timeout: int = 20) -> List[LocationResult]:
    """Search MG municipalities accent-insensitively and fetch geometry for the top match."""
    q_norm = _norm_text(query.strip())
    if not q_norm:
        return []
    index = _ensure_municipalities_index(timeout=timeout)
    starts = [r for r in index if r["norm"].startswith(q_norm)]
    contains = [r for r in index if q_norm in r["norm"] and not r["norm"].startswith(q_norm)]
    matches = (starts + contains)[:15]

    results: List[LocationResult] = []
    for idx, row in enumerate(matches):
        geom_info = fetch_municipality_geometry(row["geocodigo"], timeout=timeout) if idx == 0 else None
        extra = [p for p in (f"CH {row['sigla_ch']}" if row["sigla_ch"] else "", row["bacia_fede"], row["nomeurga"]) if p]
        label = f"{row['nome']} ({row['geocodigo']}) — {' | '.join(extra)}" if extra else row["nome"]
        results.append(
            LocationResult(
                label=label,
                municipality=row["nome"],
                geocodigo=row["geocodigo"],
                bacia_ch=row["sigla_ch"],
                bacia_federal=row["bacia_fede"],
                urga=row["nomeurga"],
                lon=geom_info["lon"] if geom_info else 0.0,
                lat=geom_info["lat"] if geom_info else 0.0,
                bbox=geom_info["bbox"] if geom_info else None,
                geometry=geom_info["geometry"] if geom_info else None,
            )
        )
    return results


def reverse_identify_point(lon: float, lat: float, timeout: int = 12) -> LocationResult:
    """Identify MG municipality, IGAM basin, and locality for a lon/lat point in EPSG:4674."""
    municipality = ""
    geocodigo = ""
    bacia_ch = ""
    bacia_fed = ""
    urga = ""
    try:
        params = {
            "service": "WFS",
            "version": "2.0.0",
            "request": "GetFeature",
            "typeNames": "IDE:ide_1108_mg_municipios_ch_pol",
            "outputFormat": "application/json",
            "srsName": DEFAULT_CRS,
            "bbox": f"{lon - 0.0005},{lat - 0.0005},{lon + 0.0005},{lat + 0.0005},{DEFAULT_CRS}",
            "count": "1",
        }
        url = f"{GEOSERVER_WFS_URL}?{urllib.parse.urlencode(params)}"
        payload = _decode_json_bytes(_http_get_bytes(url, timeout=timeout))
        feats = payload.get("features") if isinstance(payload, dict) else []
        if feats:
            props = feats[0].get("properties") or {}
            municipality = str(props.get("nome") or "").strip()
            geocodigo = str(props.get("geocodigo") or "").strip()
            bacia_ch = str(props.get("sigla_ch") or "").strip()
            bacia_fed = str(props.get("bacia_fede") or "").strip()
            urga = str(props.get("nomeurga") or "").strip()
    except Exception as exc:
        _LOGGER.debug("Municipality reverse lookup skipped: %s", exc)

    road_label = ""
    try:
        rev_params = {"f": "json", "location": f"{lon:.6f},{lat:.6f}", "langCode": "PT"}
        rev_url = f"{ARCGIS_REVERSE_GEOCODE_URL}?{urllib.parse.urlencode(rev_params)}"
        rev_payload = _decode_json_bytes(_http_get_bytes(rev_url, timeout=8))
        if isinstance(rev_payload, dict) and isinstance(rev_payload.get("address"), dict):
            addr = rev_payload["address"]
            road_label = str(addr.get("Address") or addr.get("ShortLabel") or "").strip()
    except Exception as exc:
        _LOGGER.debug("ArcGIS reverse geocode skipped: %s", exc)

    parts = [p for p in (road_label, municipality, f"CH {bacia_ch}" if bacia_ch else "", urga) if p]
    label = " — ".join(parts) if parts else f"Ponto ({lon:.5f}, {lat:.5f})"
    return LocationResult(
        label=label,
        municipality=municipality,
        geocodigo=geocodigo,
        bacia_ch=bacia_ch,
        bacia_federal=bacia_fed,
        urga=urga,
        lon=lon,
        lat=lat,
    )


def build_wms_uri(layer: SisemaLayer, crs: str = DEFAULT_CRS) -> str:
    """Build a QGIS WMS data source URI for the given IDE-Sisema layer."""
    if not layer.wms_name:
        raise ValueError(f"Camada '{layer.display_name}' não possui serviço WMS.")
    base_url = (layer.wms_url or GEOSERVER_WMS_URL).strip()
    layer_name = layer.wms_name.strip()
    if "/ide/" in base_url.lower() and layer_name.lower().startswith("ide:"):
        layer_name = layer_name.split(":", 1)[1]
    params = {
        "contextualWMSLegend": "0",
        "crs": crs,
        "dpiMode": "7",
        "format": "image/png",
        "layers": layer_name,
        "styles": "",
        "url": base_url,
    }
    return urllib.parse.urlencode(params)


def build_wfs_uri(
    layer: SisemaLayer,
    restrict_to_bbox: bool = True,
    crs: str = DEFAULT_CRS,
) -> str:
    """Build a QGIS WFS 2.0.0 data source URI for the given IDE-Sisema layer."""
    typename = layer.full_wfs_typename
    if not typename:
        raise ValueError(f"Camada '{layer.display_name}' não possui serviço WFS.")
    base_url = GEOSERVER_WFS_URL
    bbox_flag = "1" if restrict_to_bbox else "0"
    return (
        f"pagingEnabled='true' "
        f"preferCoordinatesForWfsT11='false' "
        f"restrictToRequestBBOX='{bbox_flag}' "
        f"srsname='{crs}' "
        f"typename='{typename}' "
        f"url='{base_url}' "
        f"version='2.0.0'"
    )


def build_vsicurl_uri(layer: SisemaLayer) -> str:
    """Build a GDAL /vsicurl/ URI for direct streaming of a GeoTIFF without full download."""
    if not layer.geotiff_url:
        raise ValueError(f"Camada '{layer.display_name}' não possui GeoTIFF para streaming.")
    return f"/vsicurl/{layer.geotiff_url}"


def build_map_tip_html(
    layer: SisemaLayer,
    available_fields: Optional[List[str]] = None,
) -> str:
    """Build a QGIS Map Tip HTML card prioritizing key environmental attributes."""
    fields_list = available_fields or layer.fields or []
    selected: List[str] = []
    for f_name in fields_list:
        if f_name.lower() in ("geom", "geometria", "geometry", "wkb_geometry", "the_geom"):
            continue
        selected.append(f_name)
        if len(selected) >= 8:
            break

    rows_html = []
    for field_name in selected:
        safe_label = html.escape(field_name)
        safe_field = field_name.replace('"', '""')
        rows_html.append(
            f'<tr><td style="font-weight:600;padding:2px 8px 2px 0;color:#334155;'
            f'vertical-align:top;">{safe_label}:</td>'
            f'<td style="padding:2px 0;color:#0f172a;">[% coalesce("{safe_field}", \'-\') %]</td></tr>'
        )

    title_html = html.escape(layer.display_name)
    body = "".join(rows_html) if rows_html else "<tr><td>Sem atributos disponíveis</td></tr>"
    return (
        f'<div style="font-family:Segoe UI,sans-serif;font-size:12px;max-width:360px;">'
        f'<div style="font-weight:700;color:#047857;margin-bottom:4px;'
        f'border-bottom:1px solid #cbd5e1;padding-bottom:3px;">{title_html}</div>'
        f'<table style="border-collapse:collapse;">{body}</table>'
        f"</div>"
    )
