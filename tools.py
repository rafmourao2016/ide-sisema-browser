"""Environmental due diligence (20 layers), geodesic radius analysis, styling, and PDF dossier tools."""

from __future__ import annotations

import csv
import datetime
import html
import math
import os
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional, Tuple

from qgis.PyQt.QtGui import QColor, QFont
from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsDistanceArea,
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsLayoutExporter,
    QgsLayoutItemLabel,
    QgsLayoutItemLegend,
    QgsLayoutItemMap,
    QgsLayoutItemPage,
    QgsLayoutItemPicture,
    QgsLayoutItemScaleBar,
    QgsLayoutPoint,
    QgsLayoutSize,
    QgsPointXY,
    QgsPrintLayout,
    QgsProject,
    QgsRectangle,
    QgsRendererCategory,
    QgsScaleBarSettings,
    QgsSymbol,
    QgsUnitTypes,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)

from .sisema_client import (
    DEFAULT_CRS,
    GEOSERVER_WFS_URL,
    _decode_json_bytes,
    _http_get_bytes,
    _iter_coords,
)

DEFAULT_SISEMA_BUFFER_TARGETS: List[Tuple[str, str, bool]] = [
    ("UCs Federais (ICMBio)", "IDE:ide_2010_mg_unidades_conservacao_federais_pol", True),
    ("UCs Estaduais (IEF)", "IDE:ide_2010_mg_unidades_conservacao_estaduais_pol", True),
    ("UCs Municipais", "IDE:ide_2010_mg_unidades_conservacao_municipais_pol", False),
    ("Cavidades (Área Influência)", "IDE:ide_2001_mg_raio_protecao_cavidades_pol", True),
    ("Outorgas Hídricas (IGAM)", "IDE:ide_2103_mg_outorgas_uso_recursos_hidricos_pto", True),
    ("Barragens Rejeitos/Resíduos", "IDE:ide_1901_mg_barragens_rejeitos_residuos_pto", False),
    ("Áreas Contaminadas", "IDE:ide_1902_mg_areas_contaminadas_reabilitadas_pto", False),
]

SISEMA_XRAY_LAYERS: List[Tuple[str, str, str, Tuple[str, ...], str]] = [
    ("Identificação Territorial", "Município / Bacia IGAM", "IDE:ide_1108_mg_municipios_ch_pol", ("nome", "sigla_ch", "bacia_fede"), "info"),
    ("Identificação Territorial", "URA / URFis (SEMAD)", "IDE:ide_1108_mg_mun_uras_pol", ("ura",), "info"),
    ("Identificação Territorial", "URFBio (IEF)", "IDE:ide_1108_mg_mun_urfbio_pol", ("urfbio",), "info"),
    ("Identificação Territorial", "Licenciamento Municipal", "IDE:ide_2102_mg_licenciamento_ambiental_municipal_pol", ("compentenci", "consorcio"), "info"),
    ("Áreas Protegidas e Restrições (DN 217)", "UCs Federais", "IDE:ide_2010_mg_unidades_conservacao_federais_pol", ("nome_uc", "categoria", "grupo"), "critical"),
    ("Áreas Protegidas e Restrições (DN 217)", "UCs Estaduais", "IDE:ide_2010_mg_unidades_conservacao_estaduais_pol", ("nome_uc", "categoria", "grupo"), "critical"),
    ("Áreas Protegidas e Restrições (DN 217)", "UCs Municipais", "IDE:ide_2010_mg_unidades_conservacao_municipais_pol", ("nome_uc", "categoria"), "critical"),
    ("Áreas Protegidas e Restrições (DN 217)", "Zona Amortecimento (Plano Manejo)", "IDE:ide_2011_mg_amortecimento_uc_plano_manejo_pol", ("un_conserv", "tipologia", "esfera"), "attention"),
    ("Áreas Protegidas e Restrições (DN 217)", "Zona Amortecimento (Raio 3 km)", "IDE:ide_2011_mg_amortecimento_uc_raio_3km_pol", ("nome_uc", "categoria"), "attention"),
    ("Áreas Protegidas e Restrições (DN 217)", "Reserva Biosfera Mata Atlântica", "IDE:ide_2012_mg_reserva_biosfera_mata_atlantica_pol", ("zona",), "attention"),
    ("Áreas Protegidas e Restrições (DN 217)", "Reserva Biosfera Serra Espinhaço", "IDE:ide_2012_mg_reserva_biosfera_serra_espinhaco_pol", ("nome", "categoria"), "attention"),
    ("Áreas Protegidas e Restrições (DN 217)", "Terras Indígenas (Lei 15.190)", "IDE:ide_2003_mg_terras_indigenas_dem_hom_pol", ("terrai_nom", "etnia_nome"), "critical"),
    ("Áreas Protegidas e Restrições (DN 217)", "Comunidades Quilombolas", "IDE:ide_2005_mg_terras_quilombolas_pol", ("nm_comunid", "nr_process"), "critical"),
    ("Recursos Hídricos e Riscos", "Rios Preservação Permanente", "IDE:ide_2009_mg_rios_preservacao_permanente_pol", ("noriocomp", "cocursodag"), "critical"),
    ("Recursos Hídricos e Riscos", "Cavidades (Raio Proteção)", "IDE:ide_2001_mg_raio_protecao_cavidades_pol", ("caverna", "grau_de_re"), "critical"),
    ("Recursos Hídricos e Riscos", "Potencialidade de Cavidades", "IDE:ide_2002_mg_potencialidade_cavidades_pol", ("grau_de_po",), "attention"),
    ("Recursos Hídricos e Riscos", "Mancha Inundação Barragem (PAE)", "IDE:ide_1903_mg_mancha_inundacao_pae_pol", ("estrutura", "empreended"), "critical"),
    ("Recursos Hídricos e Riscos", "Áreas Contaminadas (FEAM)", "IDE:ide_1902_mg_acr_medidas_de_controle_2025_pol", ("cod", "resp"), "critical"),
    ("Vegetação e Zoneamento", "Bioma (IBGE 2025)", "IDE:ide_0302_mg_limite_biomas_ibge_pol", ("bioma",), "info"),
    ("Vegetação e Zoneamento", "ZEE-MG Áreas Prioritárias", "IDE:ide_2401_mg_areas_prioritarias_conservacao_pol", ("indicador",), "attention"),
]

_PALETTE_HEX = [
    "#059669",
    "#2563eb",
    "#dc2626",
    "#d97706",
    "#7c3aed",
    "#0f766e",
    "#db2777",
    "#0284c7",
    "#65a30d",
    "#ea580c",
    "#4f46e5",
    "#0d9488",
    "#b91c1c",
    "#9333ea",
    "#ca8a04",
]

_STYLE_FIELD_PRIORITY = (
    "categoria",
    "tipologia",
    "grupo",
    "classe",
    "tipo",
    "zona",
    "indicador",
    "bioma",
    "grau",
    "nome",
)


def _haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Compute geodesic distance in meters between two WGS84/SIRGAS2000 points."""
    r = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _query_wfs_geojson(
    typename: str,
    params_extra: Dict[str, str],
    timeout: int = 15,
) -> dict:
    full_type = typename if ":" in typename else f"IDE:{typename}"
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": full_type,
        "outputFormat": "application/json",
        "srsName": DEFAULT_CRS,
    }
    params.update(params_extra)
    url = f"{GEOSERVER_WFS_URL}?{urllib.parse.urlencode(params)}"
    raw = _http_get_bytes(url, timeout=timeout)
    payload = _decode_json_bytes(raw)
    return payload if isinstance(payload, dict) else {}


def _point_in_ring(x: float, y: float, ring: list) -> bool:
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = float(ring[i][0]), float(ring[i][1])
        xj, yj = float(ring[j][0]), float(ring[j][1])
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _point_in_geojson(x: float, y: float, geom: dict) -> Optional[bool]:
    if not isinstance(geom, dict):
        return None
    gtype = str(geom.get("type") or "")
    coords = geom.get("coordinates")
    if not coords:
        return None
    if gtype == "Polygon":
        return _point_in_ring(x, y, coords[0]) and not any(_point_in_ring(x, y, h) for h in coords[1:])
    if gtype == "MultiPolygon":
        for poly in coords:
            if poly and _point_in_ring(x, y, poly[0]) and not any(_point_in_ring(x, y, h) for h in poly[1:]):
                return True
        return False
    return None


def _pick_prop(props: Dict[str, object], candidates: Tuple[str, ...]) -> str:
    lower_map = {str(k).lower(): v for k, v in props.items() if v not in (None, "")}
    for key in candidates:
        for k_low, val in lower_map.items():
            if key in k_low:
                text = str(val).strip()
                if text:
                    return text
    return ""


def query_sisema_within_radius(
    typename: str,
    display_name: str,
    center_lon: float,
    center_lat: float,
    radius_m: float,
    timeout: int = 20,
) -> List[Dict[str, object]]:
    """Query IDE-Sisema WFS GeoJSON within radius_m around (center_lon, center_lat) in EPSG:4674."""
    d_lat = radius_m / 111320.0
    cos_lat = max(0.2, math.cos(math.radians(center_lat)))
    d_lon = radius_m / (111320.0 * cos_lat)

    payload = _query_wfs_geojson(
        typename,
        {
            "bbox": f"{center_lon - d_lon},{center_lat - d_lat},{center_lon + d_lon},{center_lat + d_lat},{DEFAULT_CRS}",
            "count": "500",
        },
        timeout=timeout,
    )

    results: List[Dict[str, object]] = []
    for feat in payload.get("features") or []:
        if not isinstance(feat, dict):
            continue
        geom = feat.get("geometry") or {}
        pts = _iter_coords(geom.get("coordinates"))
        if not pts:
            continue

        if _point_in_geojson(center_lon, center_lat, geom) is True:
            best_dist = 0.0
            best_pt = (center_lon, center_lat)
        else:
            best_dist = float("inf")
            best_pt = pts[0]
            for px, py in pts:
                d = _haversine_m(center_lon, center_lat, px, py)
                if d < best_dist:
                    best_dist = d
                    best_pt = (px, py)

        if best_dist > radius_m:
            continue

        props = feat.get("properties") or {}
        name = _pick_prop(
            props,
            ("nome_uc", "un_conserv", "caverna", "nome_estru", "nome", "empreended", "terrai_nom", "nm_comunid", "categoria", "tipo"),
        ) or display_name
        detail = _pick_prop(
            props,
            ("categoria", "municipio", "numprocess", "grau_de_re", "grupo", "fonte_ct"),
        )

        results.append(
            {
                "category": display_name,
                "name": name,
                "detail": detail or "-",
                "distance_m": round(best_dist, 0),
                "lon": best_pt[0],
                "lat": best_pt[1],
            }
        )

    results.sort(key=lambda item: float(item["distance_m"]))
    return results


def create_geodesic_buffer_layer(
    center_lon: float,
    center_lat: float,
    radius_m: float,
    label: str = "Raio Ambiental",
) -> QgsVectorLayer:
    """Create a styled geodesic circle memory layer in EPSG:4674."""
    layer = QgsVectorLayer(f"Polygon?crs={DEFAULT_CRS}", label, "memory")
    provider = layer.dataProvider()

    d_lat = radius_m / 111320.0
    cos_lat = max(0.2, math.cos(math.radians(center_lat)))
    d_lon = radius_m / (111320.0 * cos_lat)

    ring = []
    segments = 60
    for i in range(segments):
        angle = (2.0 * math.pi * i) / segments
        ring.append(
            QgsPointXY(
                center_lon + d_lon * math.cos(angle),
                center_lat + d_lat * math.sin(angle),
            )
        )
    ring.append(ring[0])

    feat = QgsFeature()
    feat.setGeometry(QgsGeometry.fromPolygonXY([ring]))
    provider.addFeatures([feat])
    layer.updateExtents()

    symbol = QgsFillSymbol.createSimple(
        {
            "color": "5,150,105,35",
            "outline_color": "#047857",
            "outline_width": "0.9",
            "outline_style": "dash",
        }
    )
    if layer.renderer() is not None:
        layer.renderer().setSymbol(symbol)
    layer.triggerRepaint()
    return layer


def export_buffer_results_csv(results: List[Dict[str, object]], out_path: str) -> None:
    """Export environmental radius results to UTF-8 BOM CSV for Excel."""
    with open(out_path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh, delimiter=";")
        writer.writerow(["Categoria", "Nome", "Detalhe", "Distancia_m", "Lon_4674", "Lat_4674"])
        for row in results:
            writer.writerow(
                [
                    row.get("category", ""),
                    row.get("name", ""),
                    row.get("detail", ""),
                    row.get("distance_m", ""),
                    row.get("lon", ""),
                    row.get("lat", ""),
                ]
            )


def _format_xray_feature(
    fields_to_show: Tuple[str, ...],
    lower_props: Dict[str, object],
    raw_props: Dict[str, object],
) -> str:
    parts = []
    for f_name in fields_to_show:
        val = lower_props.get(f_name.lower())
        if val not in (None, ""):
            parts.append(str(val).strip())
    if not parts and raw_props:
        parts = [str(v).strip() for _, v in list(raw_props.items())[:3] if v not in (None, "")]
    return " — ".join(parts)


def _query_xray_single_layer(
    section: str,
    label: str,
    typename: str,
    fields_to_show: Tuple[str, ...],
    severity: str,
    lon: float,
    lat: float,
    bbox_4674: Optional[Tuple[float, float, float, float]],
    timeout: int,
) -> Dict[str, object]:
    try:
        if bbox_4674 is not None:
            minx, miny, maxx, maxy = bbox_4674
            bbox_str = f"{minx},{miny},{maxx},{maxy},{DEFAULT_CRS}"
        else:
            bbox_str = f"{lon - 0.0002},{lat - 0.0002},{lon + 0.0002},{lat + 0.0002},{DEFAULT_CRS}"

        payload = _query_wfs_geojson(
            typename,
            {"bbox": bbox_str, "count": "15"},
            timeout=timeout,
        )
        all_features = payload.get("features") or []
        if bbox_4674 is None:
            exact = [f for f in all_features if _point_in_geojson(lon, lat, f.get("geometry") or {}) is True]
            features = exact if exact else all_features
        else:
            features = all_features

        entries: List[str] = []
        for feat in features:
            props = feat.get("properties") or {}
            lower_props = {str(k).lower(): v for k, v in props.items()}
            entry = _format_xray_feature(fields_to_show, lower_props, props)
            if entry and entry not in entries:
                entries.append(entry)

        return {
            "section": section,
            "label": label,
            "values": entries,
            "severity": severity,
            "error": "",
        }
    except Exception as exc:
        return {
            "section": section,
            "label": label,
            "values": [],
            "severity": severity,
            "error": str(exc),
        }


def run_environmental_xray(
    lon: float,
    lat: float,
    bbox_4674: Optional[Tuple[float, float, float, float]] = None,
    area_ha: Optional[float] = None,
    timeout: int = 15,
) -> Dict[str, object]:
    """Cross-query all 20 SISEMA_XRAY_LAYERS in parallel for a point or property polygon."""
    sections: Dict[str, List[Dict[str, object]]] = {}
    for sec, _, _, _, _ in SISEMA_XRAY_LAYERS:
        sections.setdefault(sec, [])

    results_by_idx: Dict[int, Dict[str, object]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        future_map = {
            pool.submit(
                _query_xray_single_layer,
                sec,
                lbl,
                tp,
                flds,
                sev,
                lon,
                lat,
                bbox_4674,
                timeout,
            ): idx
            for idx, (sec, lbl, tp, flds, sev) in enumerate(SISEMA_XRAY_LAYERS)
        }
        for fut in as_completed(future_map):
            idx = future_map[fut]
            results_by_idx[idx] = fut.result()

    critical_hits: List[str] = []
    attention_hits: List[str] = []
    for idx in range(len(SISEMA_XRAY_LAYERS)):
        item = results_by_idx[idx]
        sections[str(item["section"])].append(item)
        if item["values"]:
            if item["severity"] == "critical":
                critical_hits.append(str(item["label"]))
            elif item["severity"] == "attention":
                attention_hits.append(str(item["label"]))

    if critical_hits:
        alert_level = "critical"
        alert_summary = f"RESTRIÇÃO CRÍTICA DETECTADA ({len(critical_hits)}): " + ", ".join(critical_hits)
    elif attention_hits:
        alert_level = "attention"
        alert_summary = f"ATENÇÃO AMBIENTAL ({len(attention_hits)}): " + ", ".join(attention_hits)
    else:
        alert_level = "low"
        alert_summary = "Sem restrições ambientais críticas detectadas nas camadas consultadas."

    return {
        "lon": lon,
        "lat": lat,
        "area_ha": area_ha,
        "alert_level": alert_level,
        "alert_summary": alert_summary,
        "sections": sections,
    }


def extract_active_polygon_4674(
    layer: QgsVectorLayer,
    project: QgsProject,
) -> Optional[Dict[str, object]]:
    """Extract centroid, bbox, and ellipsoidal area (ha) from selected/first polygon(s) of layer."""
    if not isinstance(layer, QgsVectorLayer) or layer.geometryType() != QgsWkbTypes.GeometryType.PolygonGeometry:
        return None

    feats = layer.selectedFeatures()
    if not feats:
        feats = [f for _, f in zip(range(20), layer.getFeatures())]
    geoms = [f.geometry() for f in feats if f.hasGeometry() and not f.geometry().isEmpty()]
    if not geoms:
        return None

    merged = QgsGeometry.unaryUnion(geoms)
    if merged.isEmpty():
        return None

    crs_4674 = QgsCoordinateReferenceSystem(DEFAULT_CRS)
    if layer.crs().isValid() and layer.crs() != crs_4674:
        xform = QgsCoordinateTransform(layer.crs(), crs_4674, project)
        merged.transform(xform)

    da = QgsDistanceArea()
    da.setSourceCrs(crs_4674, project.transformContext())
    da.setEllipsoid("GRS80")
    area_m2 = da.measureArea(merged)
    area_ha = area_m2 / 10000.0

    bbox = merged.boundingBox()
    centroid = merged.centroid().asPoint()
    return {
        "lon": centroid.x(),
        "lat": centroid.y(),
        "bbox_4674": (bbox.xMinimum(), bbox.yMinimum(), bbox.xMaximum(), bbox.yMaximum()),
        "area_ha": area_ha,
        "name": layer.name(),
    }


def create_highlight_layer(
    geojson_geom: dict,
    label: str = "Município / Área Consultada",
) -> Optional[QgsVectorLayer]:
    """Create a highlighted emerald polygon memory layer from a GeoJSON Polygon/MultiPolygon."""
    if not isinstance(geojson_geom, dict):
        return None
    gtype = str(geojson_geom.get("type") or "")
    coords = geojson_geom.get("coordinates")
    if not coords:
        return None

    if gtype == "Polygon":
        polygons = [coords]
    elif gtype == "MultiPolygon":
        polygons = coords
    else:
        return None

    layer = QgsVectorLayer(f"Polygon?crs={DEFAULT_CRS}", label, "memory")
    provider = layer.dataProvider()
    feats = []
    for poly_rings in polygons:
        qgs_rings = [
            [QgsPointXY(float(pt[0]), float(pt[1])) for pt in ring if len(pt) >= 2]
            for ring in poly_rings
        ]
        if qgs_rings and qgs_rings[0]:
            feat = QgsFeature()
            feat.setGeometry(QgsGeometry.fromPolygonXY(qgs_rings))
            feats.append(feat)
    if not feats:
        return None

    provider.addFeatures(feats)
    layer.updateExtents()
    symbol = QgsFillSymbol.createSimple(
        {
            "color": "16,185,129,40",
            "outline_color": "#047857",
            "outline_width": "1.0",
        }
    )
    if layer.renderer() is not None:
        layer.renderer().setSymbol(symbol)
    layer.triggerRepaint()
    return layer


def format_environmental_report(
    xray: Dict[str, object],
    header_label: str = "",
    compact_pdf: bool = False,
) -> Tuple[str, str]:
    """Format 20-layer environmental screening result as (plain_text, html_report)."""
    lon = float(xray.get("lon", 0.0))
    lat = float(xray.get("lat", 0.0))
    area_ha = xray.get("area_ha")
    alert_level = str(xray.get("alert_level") or "low")
    alert_summary = str(xray.get("alert_summary") or "")
    sections = xray.get("sections") or {}

    title = header_label or "Triagem Ambiental MG — IDE-Sisema"
    area_txt = f" | Área: {float(area_ha):.2f} ha" if area_ha is not None else ""
    coord_line = f"Coordenadas ({DEFAULT_CRS}): Lon={lon:.5f}, Lat={lat:.5f}{area_txt}"

    plain_lines = [title, coord_line, alert_summary, ""]

    font_px = "8px" if compact_pdf else "10px"
    pad_cell = "1px 6px 1px 0" if compact_pdf else "1.5px 6px 1.5px 0"
    pad_val = "1px 0" if compact_pdf else "1.5px 0"
    label_w = "32%" if compact_pdf else "37%"
    sec_top = "3px" if compact_pdf else "5px"

    banner_colors = {
        "critical": ("#fee2e2", "#991b1b"),
        "attention": ("#fef3c7", "#92400e"),
        "low": ("#dcfce7", "#166534"),
    }
    bg_hex, fg_hex = banner_colors.get(alert_level, ("#dcfce7", "#166534"))

    html_parts = [f'<div style="font-family:Segoe UI,sans-serif;font-size:{font_px};">']
    if not compact_pdf:
        html_parts.extend(
            [
                f'<div style="font-weight:700;font-size:11px;color:#047857;">{html.escape(title)}</div>',
                f'<div style="color:#475569;margin-bottom:4px;">{html.escape(coord_line)}</div>',
                f'<div style="background:{bg_hex};color:{fg_hex};font-weight:700;padding:4px 6px;'
                f'border-radius:3px;margin-bottom:5px;">{html.escape(alert_summary)}</div>',
            ]
        )

    for sec_name, items in sections.items():
        plain_lines.append(f"=== {sec_name} ===")
        html_parts.append(
            f'<div style="font-weight:700;color:#1e293b;margin-top:{sec_top};'
            f'border-bottom:1px solid #cbd5e1;padding-bottom:1px;">{html.escape(sec_name)}</div>'
            '<table style="border-collapse:collapse;width:100%;margin-top:1px;">'
        )
        for item in items:
            lbl = str(item.get("label") or "")
            vals = item.get("values") or []
            err = str(item.get("error") or "")
            sev = str(item.get("severity") or "info")
            if err:
                val_txt = f"Erro na consulta ({err})"
                color = "#b91c1c"
            elif vals:
                val_txt = "; ".join(vals)
                if sev == "critical":
                    color = "#b91c1c"
                elif sev == "attention":
                    color = "#b45309"
                else:
                    color = "#0f172a"
            else:
                val_txt = "Sem incidência registrada"
                color = "#64748b"

            plain_lines.append(f"- {lbl}: {val_txt}")
            html_parts.append(
                f'<tr><td style="font-weight:600;padding:{pad_cell};color:#334155;'
                f'width:{label_w};vertical-align:top;">{html.escape(lbl)}:</td>'
                f'<td style="padding:{pad_val};color:{color};">{html.escape(val_txt)}</td></tr>'
            )
        plain_lines.append("")
        html_parts.append("</table>")

    html_parts.append("</div>")
    return "\n".join(plain_lines), "".join(html_parts)


def export_environmental_dossier_pdf(
    project: QgsProject,
    xray: Dict[str, object],
    map_extent: QgsRectangle,
    map_crs: QgsCoordinateReferenceSystem,
    layers: list,
    output_path: str,
    header_label: str = "",
    buffer_summary: str = "",
) -> Tuple[bool, str]:
    """Generate an A4 Portrait executive environmental screening PDF dossier."""
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName("IDE-Sisema Dossiê Ambiental MG")

    page = layout.pageCollection().page(0)
    if page is not None:
        page.setPageSize("A4", QgsLayoutItemPage.Orientation.Portrait)

    # Header
    title_item = QgsLayoutItemLabel(layout)
    title_item.setText("DOSSIÊ DE TRIAGEM AMBIENTAL — MINAS GERAIS (IDE-SISEMA)")
    title_item.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
    title_item.setFontColor(QColor("#047857"))
    title_item.attemptMove(QgsLayoutPoint(10, 6, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    title_item.attemptResize(QgsLayoutSize(190, 8, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(title_item)

    now_str = datetime.datetime.now().strftime("%d/%m/%Y %H:%M")
    area_ha = xray.get("area_ha")
    area_str = f"  |  Área: {float(area_ha):.2f} ha" if area_ha is not None else ""
    sub_item = QgsLayoutItemLabel(layout)
    sub_item.setText(f"{header_label or 'Consulta IDE-Sisema MG'}{area_str}  |  {now_str}  |  {DEFAULT_CRS}")
    sub_item.setFont(QFont("Segoe UI", 8))
    sub_item.setFontColor(QColor("#475569"))
    sub_item.attemptMove(QgsLayoutPoint(10, 13, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    sub_item.attemptResize(QgsLayoutSize(190, 6, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(sub_item)

    # Alert banner
    alert_level = str(xray.get("alert_level") or "low")
    alert_summary = str(xray.get("alert_summary") or "")
    banner_palette = {
        "critical": ("#fee2e2", "#991b1b"),
        "attention": ("#fef3c7", "#92400e"),
        "low": ("#dcfce7", "#166534"),
    }
    bg_hex, fg_hex = banner_palette.get(alert_level, ("#dcfce7", "#166534"))
    alert_item = QgsLayoutItemLabel(layout)
    alert_item.setText(alert_summary)
    alert_item.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
    alert_item.setFontColor(QColor(fg_hex))
    alert_item.setBackgroundEnabled(True)
    alert_item.setBackgroundColor(QColor(bg_hex))
    alert_item.setMarginX(2)
    alert_item.setMarginY(1)
    alert_item.attemptMove(QgsLayoutPoint(10, 19, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    alert_item.attemptResize(QgsLayoutSize(190, 8, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(alert_item)

    # Map frame (y=29..104 mm)
    map_item = QgsLayoutItemMap(layout)
    map_item.setRect(20, 20, 20, 20)
    map_item.attemptMove(QgsLayoutPoint(10, 29, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    map_item.attemptResize(QgsLayoutSize(190, 75, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    if map_crs.isValid():
        map_item.setCrs(map_crs)
    map_item.zoomToExtent(map_extent)
    if layers:
        map_item.setLayers(layers)
    map_item.setBackgroundEnabled(True)
    map_item.setBackgroundColor(QColor("#f8fafc"))
    map_item.setFrameEnabled(True)
    layout.addLayoutItem(map_item)

    # Scale bar over map bottom-left
    scale_item = QgsLayoutItemScaleBar(layout)
    scale_item.setStyle("Single Box")
    scale_item.setLinkedMap(map_item)
    scale_item.setUnits(QgsUnitTypes.DistanceUnit.DistanceKilometers)
    scale_item.setUnitLabel("km")
    scale_item.setSegmentSizeMode(QgsScaleBarSettings.SegmentSizeMode.FitWidth)
    scale_item.setMinimumBarWidth(25)
    scale_item.setMaximumBarWidth(55)
    scale_item.setNumberOfSegments(2)
    scale_item.setNumberOfSegmentsLeft(0)
    scale_item.setBackgroundEnabled(True)
    scale_item.setBackgroundColor(QColor(255, 255, 255, 215))
    scale_item.update()
    scale_item.attemptMove(QgsLayoutPoint(13, 93, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(scale_item)

    # North arrow over map top-right
    north_item = QgsLayoutItemPicture(layout)
    north_item.setPicturePath(":/images/north_arrows/layout_default_north_arrow.svg")
    north_item.attemptMove(QgsLayoutPoint(184, 32, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    north_item.attemptResize(QgsLayoutSize(12, 14, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(north_item)

    # Report HTML box (y=107..282 mm, opaque white background)
    _, html_body = format_environmental_report(xray, header_label=header_label, compact_pdf=True)
    if buffer_summary and "Total encontrado:" in buffer_summary:
        html_body += (
            '<div style="font-family:Segoe UI,sans-serif;font-size:8px;margin-top:3px;'
            'padding-top:2px;border-top:1px solid #cbd5e1;">'
            '<b>Entorno analisado:</b> ' + html.escape(buffer_summary) + "</div>"
        )

    report_item = QgsLayoutItemLabel(layout)
    report_item.setMode(QgsLayoutItemLabel.Mode.ModeHtml)
    report_item.setText(html_body)
    report_item.setMarginX(2.5)
    report_item.setMarginY(2.0)
    report_item.setBackgroundEnabled(True)
    report_item.setBackgroundColor(QColor("#ffffff"))
    report_item.setFrameEnabled(True)
    report_item.attemptMove(QgsLayoutPoint(10, 107, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    report_item.attemptResize(QgsLayoutSize(190, 175, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(report_item)

    # Footer
    footer_item = QgsLayoutItemLabel(layout)
    footer_item.setText("Fonte: IDE-Sisema MG (SEMAD / IEF / IGAM / FEAM)  |  Gerado via IDE-Sisema MG Browser (QGIS)")
    footer_item.setFont(QFont("Segoe UI", 8))
    footer_item.setFontColor(QColor("#64748b"))
    footer_item.attemptMove(QgsLayoutPoint(10, 285, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    footer_item.attemptResize(QgsLayoutSize(190, 6, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(footer_item)

    exporter = QgsLayoutExporter(layout)
    res = exporter.exportToPdf(output_path, QgsLayoutExporter.PdfExportSettings())
    if res == QgsLayoutExporter.ExportResult.Success:
        return True, output_path
    return False, f"Falha ao gerar Dossiê Ambiental PDF (código {int(res)})."


def export_vector_clip(
    layer: QgsVectorLayer,
    extent: QgsRectangle,
    extent_crs: QgsCoordinateReferenceSystem,
    output_path: str,
    project: QgsProject,
) -> Tuple[bool, str]:
    """Export active vector layer clipped to extent in GPKG, DXF, XLSX, or KML."""
    ext = os.path.splitext(output_path)[1].lower()
    driver = {".gpkg": "GPKG", ".dxf": "DXF", ".xlsx": "XLSX", ".kml": "KML"}.get(ext, "GPKG")

    clip_extent = QgsRectangle(extent)
    if extent_crs.isValid() and layer.crs().isValid() and extent_crs != layer.crs():
        clip_extent = QgsCoordinateTransform(extent_crs, layer.crs(), project).transformBoundingBox(clip_extent)

    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = driver
    options.fileEncoding = "UTF-8"
    options.filterExtent = clip_extent

    if driver == "DXF":
        options.skipAttributeCreation = True
    elif driver == "KML":
        wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
        if layer.crs().isValid() and layer.crs() != wgs84:
            options.ct = QgsCoordinateTransform(layer.crs(), wgs84, project)

    err_code, err_msg, *_ = QgsVectorFileWriter.writeAsVectorFormatV3(
        layer,
        output_path,
        project.transformContext(),
        options,
    )
    if err_code == QgsVectorFileWriter.WriterError.NoError:
        return True, output_path
    return False, err_msg or f"Erro ao exportar ({int(err_code)})"


def choose_best_category_field(layer: QgsVectorLayer) -> Optional[str]:
    """Pick the best categorical attribute field for auto-styling."""
    fields = [
        f.name()
        for f in layer.fields()
        if f.name().lower() not in ("geom", "geometria", "geometry", "wkb_geometry", "fid", "id")
    ]
    if not fields:
        return None

    def score_field(name: str) -> Tuple[int, int]:
        low = name.lower()
        kw_rank = len(_STYLE_FIELD_PRIORITY)
        for idx, kw in enumerate(_STYLE_FIELD_PRIORITY):
            if kw in low:
                kw_rank = idx
                break
        idx_f = layer.fields().indexFromName(name)
        n_uniq = len(layer.uniqueValues(idx_f, 35))
        usable = 0 if 2 <= n_uniq <= 30 else 1
        return (usable, kw_rank)

    return sorted(fields, key=score_field)[0]


def _color_for_index(idx: int, total: int) -> QColor:
    if idx < len(_PALETTE_HEX):
        return QColor(_PALETTE_HEX[idx])
    hue = int((idx * 360) / max(total, 1)) % 360
    return QColor.fromHsl(hue, 185, 130)


def auto_style_vector_layer(
    layer: QgsVectorLayer,
    field_name: Optional[str] = None,
) -> Tuple[str, int]:
    """Apply a categorized color renderer to a vector layer."""
    target_field = field_name or choose_best_category_field(layer)
    if not target_field:
        raise ValueError("A camada não possui atributos disponíveis para categorização.")

    field_idx = layer.fields().indexFromName(target_field)
    if field_idx < 0:
        raise ValueError(f"Campo '{target_field}' não encontrado na camada.")

    raw_values = sorted(
        {v for v in layer.uniqueValues(field_idx, 50) if v not in (None, "")},
        key=lambda val: str(val),
    )
    if not raw_values:
        raise ValueError(f"O campo '{target_field}' não possui valores preenchidos na área carregada.")

    categories: List[QgsRendererCategory] = []
    total = len(raw_values)
    for idx, val in enumerate(raw_values):
        symbol = QgsSymbol.defaultSymbol(layer.geometryType())
        symbol.setColor(_color_for_index(idx, total))
        if symbol.symbolLayerCount() > 0:
            s_layer = symbol.symbolLayer(0)
            if hasattr(s_layer, "setStrokeColor"):
                s_layer.setStrokeColor(QColor("#1e293b"))
        categories.append(QgsRendererCategory(val, symbol, str(val)))

    layer.setRenderer(QgsCategorizedSymbolRenderer(target_field, categories))
    layer.triggerRepaint()
    return target_field, len(categories)


def export_quick_layout(
    project: QgsProject,
    map_extent: QgsRectangle,
    map_crs: QgsCoordinateReferenceSystem,
    layers: list,
    output_path: str,
    title: str,
    subtitle: str = "IDE-Sisema MG / SEMAD",
) -> Tuple[bool, str]:
    """Build an A4 Landscape print layout and export to PDF or PNG."""
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName("IDE-Sisema Prancha Rápida")

    title_item = QgsLayoutItemLabel(layout)
    title_item.setText(title or "Mapa Ambiental - Minas Gerais")
    title_item.setFont(QFont("Segoe UI", 16, QFont.Weight.Bold))
    title_item.attemptMove(QgsLayoutPoint(10, 6, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    title_item.attemptResize(QgsLayoutSize(277, 10, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(title_item)

    sub_item = QgsLayoutItemLabel(layout)
    sub_item.setText(subtitle or "IDE-Sisema MG / SEMAD")
    sub_item.setFont(QFont("Segoe UI", 9))
    sub_item.setFontColor(QColor("#475569"))
    sub_item.attemptMove(QgsLayoutPoint(10, 15, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    sub_item.attemptResize(QgsLayoutSize(277, 7, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(sub_item)

    map_item = QgsLayoutItemMap(layout)
    map_item.setRect(20, 20, 20, 20)
    map_item.attemptMove(QgsLayoutPoint(10, 24, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    map_item.attemptResize(QgsLayoutSize(215, 166, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    if map_crs.isValid():
        map_item.setCrs(map_crs)
    map_item.zoomToExtent(map_extent)
    if layers:
        map_item.setLayers(layers)
    map_item.setFrameEnabled(True)
    layout.addLayoutItem(map_item)

    legend_item = QgsLayoutItemLegend(layout)
    legend_item.setTitle("Legenda")
    legend_item.setLinkedMap(map_item)
    legend_item.setLegendFilterByMapEnabled(True)
    legend_item.attemptMove(QgsLayoutPoint(230, 24, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    legend_item.attemptResize(QgsLayoutSize(57, 130, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    legend_item.setFrameEnabled(True)
    layout.addLayoutItem(legend_item)

    scale_item = QgsLayoutItemScaleBar(layout)
    scale_item.setStyle("Single Box")
    scale_item.setLinkedMap(map_item)
    scale_item.setUnits(QgsUnitTypes.DistanceUnit.DistanceKilometers)
    scale_item.setUnitLabel("km")
    scale_item.setSegmentSizeMode(QgsScaleBarSettings.SegmentSizeMode.FitWidth)
    scale_item.setMinimumBarWidth(25)
    scale_item.setMaximumBarWidth(55)
    scale_item.setNumberOfSegments(2)
    scale_item.setNumberOfSegmentsLeft(0)
    scale_item.update()
    scale_item.attemptMove(QgsLayoutPoint(10, 193, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(scale_item)

    north_item = QgsLayoutItemPicture(layout)
    north_item.setPicturePath(":/images/north_arrows/layout_default_north_arrow.svg")
    north_item.attemptMove(QgsLayoutPoint(272, 162, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    north_item.attemptResize(QgsLayoutSize(14, 18, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(north_item)

    footer_item = QgsLayoutItemLabel(layout)
    crs_auth = map_crs.authid() if map_crs.isValid() else DEFAULT_CRS
    footer_item.setText(f"SRC: {crs_auth}  |  Fonte: IDE-Sisema MG (SEMAD / IEF / IGAM / FEAM)")
    footer_item.setFont(QFont("Segoe UI", 8))
    footer_item.setFontColor(QColor("#64748b"))
    footer_item.attemptMove(QgsLayoutPoint(165, 196, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    footer_item.attemptResize(QgsLayoutSize(122, 8, QgsUnitTypes.LayoutUnit.LayoutMillimeters))
    layout.addLayoutItem(footer_item)

    exporter = QgsLayoutExporter(layout)
    if output_path.lower().endswith(".pdf"):
        res = exporter.exportToPdf(output_path, QgsLayoutExporter.PdfExportSettings())
    else:
        settings = QgsLayoutExporter.ImageExportSettings()
        settings.dpi = 200
        res = exporter.exportToImage(output_path, settings)

    if res == QgsLayoutExporter.ExportResult.Success:
        return True, output_path
    return False, f"Falha na exportação (código {int(res)})."
