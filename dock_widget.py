"""Dockable widget for browsing IDE-Sisema MG layers, municipalities, and DN 217 screening."""

from __future__ import annotations

import json
import logging
import os
from typing import Dict, List, Optional

from qgis.PyQt.QtCore import QThread, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
)
from qgis.gui import QgsMapToolEmitPoint, QgsVertexMarker

from .sisema_client import (
    DEFAULT_CRS,
    ESRI_SAT_XYZ_URI,
    MG_EXTENT,
    TOPO_XYZ_URI,
    LocationResult,
    SisemaLayer,
    build_map_tip_html,
    build_vsicurl_uri,
    build_wfs_uri,
    build_wms_uri,
    check_service_health,
    fetch_catalog,
    fetch_municipality_geometry,
    reverse_identify_point,
    search_municipality,
)
from .tools import (
    DEFAULT_SISEMA_BUFFER_TARGETS,
    auto_style_vector_layer,
    create_geodesic_buffer_layer,
    create_highlight_layer,
    export_buffer_results_csv,
    export_environmental_dossier_pdf,
    export_quick_layout,
    export_vector_clip,
    extract_active_polygon_4674,
    format_environmental_report,
    query_sisema_within_radius,
    run_environmental_xray,
)

_LOGGER = logging.getLogger(__name__)


class CatalogWorker(QThread):
    """Background worker to load IDE-Sisema /api/layers catalog."""

    finished_ok = pyqtSignal(list, str)
    failed = pyqtSignal(str)

    def __init__(self, cache_path: str, force_refresh: bool = False):
        super().__init__()
        self.cache_path = cache_path
        self.force_refresh = force_refresh

    def run(self) -> None:
        try:
            layers, source = fetch_catalog(
                cache_path=self.cache_path,
                force_refresh=self.force_refresh,
            )
            self.finished_ok.emit(layers, source)
        except Exception as exc:
            self.failed.emit(str(exc))


class HealthWorker(QThread):
    """Background worker to test IDE-Sisema GeoServer WMS GetCapabilities."""

    finished_ok = pyqtSignal(bool, str)

    def run(self) -> None:
        ok, msg = check_service_health()
        self.finished_ok.emit(ok, msg)


class MunicipalitySearchWorker(QThread):
    """Background worker to search Minas Gerais municipalities."""

    finished_ok = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, query: str):
        super().__init__()
        self.query = query

    def run(self) -> None:
        try:
            results = search_municipality(self.query)
            self.finished_ok.emit(results)
        except Exception as exc:
            self.failed.emit(str(exc))


class ReverseIdentifyWorker(QThread):
    """Background worker to reverse identify a map-clicked point in MG."""

    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, lon: float, lat: float):
        super().__init__()
        self.lon = lon
        self.lat = lat

    def run(self) -> None:
        try:
            res = reverse_identify_point(self.lon, self.lat)
            self.finished_ok.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))


class BufferAnalysisWorker(QThread):
    """Background worker to query IDE-Sisema WFS layers within a geodesic radius."""

    finished_ok = pyqtSignal(list, dict)
    failed = pyqtSignal(str)

    def __init__(self, targets: list, center_lon: float, center_lat: float, radius_m: float):
        super().__init__()
        self.targets = targets
        self.center_lon = center_lon
        self.center_lat = center_lat
        self.radius_m = radius_m

    def run(self) -> None:
        all_rows = []
        counts = {}
        try:
            for label, typename in self.targets:
                rows = query_sisema_within_radius(
                    typename=typename,
                    display_name=label,
                    center_lon=self.center_lon,
                    center_lat=self.center_lat,
                    radius_m=self.radius_m,
                )
                counts[label] = len(rows)
                all_rows.extend(rows)
            all_rows.sort(key=lambda row: float(row["distance_m"]))
            self.finished_ok.emit(all_rows, counts)
        except Exception as exc:
            self.failed.emit(str(exc))


class EnvXrayWorker(QThread):
    """Background worker to run 20-layer environmental screening."""

    finished_ok = pyqtSignal(dict, str)
    failed = pyqtSignal(str)

    def __init__(
        self,
        lon: float,
        lat: float,
        bbox_4674=None,
        area_ha: Optional[float] = None,
        header_label: str = "",
    ):
        super().__init__()
        self.lon = lon
        self.lat = lat
        self.bbox_4674 = bbox_4674
        self.area_ha = area_ha
        self.header_label = header_label

    def run(self) -> None:
        try:
            xray = run_environmental_xray(
                lon=self.lon,
                lat=self.lat,
                bbox_4674=self.bbox_4674,
                area_ha=self.area_ha,
            )
            self.finished_ok.emit(xray, self.header_label)
        except Exception as exc:
            self.failed.emit(str(exc))


class IdeSisemaDockWidget(QDockWidget):
    """Main dock widget for the IDE-Sisema MG Browser plugin."""

    def __init__(self, iface, plugin_dir: str, parent=None):
        super().__init__("IDE-Sisema MG Browser", parent)
        self.iface = iface
        self.plugin_dir = plugin_dir
        self.cache_dir = os.path.join(plugin_dir, "cache")
        self.catalog_cache_path = os.path.join(self.cache_dir, "idesisema_layers.json")
        self.presets_path = os.path.join(self.cache_dir, "filter_presets.json")

        self._all_layers: List[SisemaLayer] = []
        self._filtered_layers: List[SisemaLayer] = []
        self._location_results: List[LocationResult] = []
        self._buffer_results: List[dict] = []
        self._buffer_checks: List[tuple] = []
        self._last_xray: Optional[dict] = None
        self._last_xray_header: str = ""
        self._xray_plain_text: str = ""
        self._xray_html_text: str = ""
        self._presets: Dict[str, str] = {}
        self._workers: List[QThread] = []
        self._marker: Optional[QgsVertexMarker] = None
        self._loc_map_tool: Optional[QgsMapToolEmitPoint] = None
        self._xray_map_tool: Optional[QgsMapToolEmitPoint] = None
        self._prev_map_tool = None

        self.setObjectName("IdeSisemaDockWidget")
        self._build_ui()
        self._load_presets()
        self._connect_signals()
        self._refresh_active_layer_label()
        self.load_catalog(force_refresh=False)
        self.check_health()

    def _build_ui(self) -> None:
        container = QWidget(self)
        root = QVBoxLayout(container)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        status_row = QHBoxLayout()
        self.lbl_status = QLabel("Status: verificando...")
        self.btn_test_health = QPushButton("Testar")
        self.btn_refresh_catalog = QPushButton("Atualizar Catálogo")
        status_row.addWidget(self.lbl_status, 1)
        status_row.addWidget(self.btn_test_health)
        status_row.addWidget(self.btn_refresh_catalog)
        root.addLayout(status_row)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_catalog_tab(), "Camadas")
        self.tabs.addTab(self._build_location_tab(), "Municípios & Entorno")
        self.tabs.addTab(self._build_xray_tab(), "Triagem DN 217")
        self.tabs.addTab(self._build_filters_tab(), "Filtros")
        self.tabs.addTab(self._build_style_layout_tab(), "Estilo & Prancha")
        root.addWidget(self.tabs, 1)

        self.setWidget(container)

    def _build_catalog_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(4, 6, 4, 4)
        layout.setSpacing(6)

        self.txt_search_layer = QLineEdit()
        self.txt_search_layer.setPlaceholderText("Filtrar 1.523 camadas (ex.: reserva, car, outorga, mata)...")
        self.txt_search_layer.setClearButtonEnabled(True)
        layout.addWidget(self.txt_search_layer)

        grp_row = QHBoxLayout()
        self.cmb_group = QComboBox()
        self.cmb_group.addItem("Todos os grupos (22)", "")
        self.cmb_subgroup = QComboBox()
        self.cmb_subgroup.addItem("Todos os subgrupos", "")
        grp_row.addWidget(self.cmb_group, 1)
        grp_row.addWidget(self.cmb_subgroup, 1)
        layout.addLayout(grp_row)

        self.chk_geotiff_only = QCheckBox("Apenas camadas com Raster GeoTIFF (/vsicurl/)")
        layout.addWidget(self.chk_geotiff_only)

        self.tbl_layers = QTableWidget(0, 3)
        self.tbl_layers.setHorizontalHeaderLabels(["Camada", "Grupo", "Serviços"])
        self.tbl_layers.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_layers.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_layers.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_layers.setSortingEnabled(False)
        self.tbl_layers.verticalHeader().setVisible(False)
        header = self.tbl_layers.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.tbl_layers.setColumnWidth(1, 130)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.tbl_layers, 1)

        self.lbl_count = QLabel("0 camadas exibidas")
        layout.addWidget(self.lbl_count)

        self.txt_meta = QTextEdit()
        self.txt_meta.setReadOnly(True)
        self.txt_meta.setMaximumHeight(92)
        self.txt_meta.setPlaceholderText("Selecione uma camada para ver grupo, subgrupo, tipo e campos...")
        layout.addWidget(self.txt_meta)

        self.chk_bbox_only = QCheckBox("WFS: apenas área visível (recomendado para MG)")
        self.chk_bbox_only.setChecked(True)
        layout.addWidget(self.chk_bbox_only)

        base_row = QHBoxLayout()
        self.btn_add_mg_limit = QPushButton("+ Limite MG")
        self.btn_add_topo = QPushButton("+ Mapa Topo")
        self.btn_add_sat = QPushButton("+ Satélite (Esri)")
        base_row.addWidget(self.btn_add_mg_limit)
        base_row.addWidget(self.btn_add_topo)
        base_row.addWidget(self.btn_add_sat)
        layout.addLayout(base_row)

        srv_row = QHBoxLayout()
        self.btn_add_wms = QPushButton("+ Adicionar WMS")
        self.btn_add_wfs = QPushButton("+ Adicionar WFS")
        self.btn_add_geotiff = QPushButton("+ Streaming GeoTIFF")
        self.btn_add_geotiff.setEnabled(False)
        srv_row.addWidget(self.btn_add_wms)
        srv_row.addWidget(self.btn_add_wfs)
        srv_row.addWidget(self.btn_add_geotiff)
        layout.addLayout(srv_row)

        self.btn_export_clip = QPushButton("Exportar Recorte (GPKG / DXF / XLSX / KML)")
        layout.addWidget(self.btn_export_clip)
        return tab

    def _build_location_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(4, 6, 4, 4)
        layout.setSpacing(6)

        self.btn_pick_loc_map = QPushButton("Clicar no Mapa (Identificar Município / Bacia)")
        self.btn_pick_loc_map.setCheckable(True)
        layout.addWidget(self.btn_pick_loc_map)

        search_row = QHBoxLayout()
        self.txt_municipality = QLineEdit()
        self.txt_municipality.setPlaceholderText("Buscar município em MG (ex.: Uberlândia, Mariana)...")
        self.btn_search_mun = QPushButton("Buscar")
        self.btn_clear_marker = QPushButton("Limpar")
        search_row.addWidget(self.txt_municipality, 1)
        search_row.addWidget(self.btn_search_mun)
        search_row.addWidget(self.btn_clear_marker)
        layout.addLayout(search_row)

        self.lst_locations = QListWidget()
        self.lst_locations.setMaximumHeight(95)
        layout.addWidget(self.lst_locations)

        self.btn_zoom_location = QPushButton("Ir para Município / Destacar Limite")
        layout.addWidget(self.btn_zoom_location)

        grp_buf = QGroupBox("Análise de Entorno Ambiental por Raio")
        buf_layout = QVBoxLayout(grp_buf)
        buf_layout.setContentsMargins(6, 8, 6, 6)
        buf_layout.setSpacing(4)

        radius_row = QHBoxLayout()
        radius_row.addWidget(QLabel("Raio:"))
        self.cmb_radius = QComboBox()
        for meters, lbl in ((1000, "1 km"), (3000, "3 km"), (5000, "5 km"), (10000, "10 km")):
            self.cmb_radius.addItem(lbl, meters)
        self.cmb_radius.setCurrentIndex(2)
        self.btn_run_buffer = QPushButton("Analisar Entorno")
        self.btn_export_buffer_csv = QPushButton("Exportar CSV")
        self.btn_export_buffer_csv.setEnabled(False)
        radius_row.addWidget(self.cmb_radius)
        radius_row.addWidget(self.btn_run_buffer, 1)
        radius_row.addWidget(self.btn_export_buffer_csv)
        buf_layout.addLayout(radius_row)

        grid = QGridLayout()
        grid.setSpacing(2)
        self._buffer_checks = []
        for idx, (label, typename, default_on) in enumerate(DEFAULT_SISEMA_BUFFER_TARGETS):
            chk = QCheckBox(label)
            chk.setChecked(default_on)
            grid.addWidget(chk, idx // 2, idx % 2)
            self._buffer_checks.append((chk, label, typename))
        buf_layout.addLayout(grid)

        self.lbl_buffer_summary = QLabel("Selecione um local (ou use o centro do mapa) e clique em Analisar Entorno.")
        self.lbl_buffer_summary.setWordWrap(True)
        buf_layout.addWidget(self.lbl_buffer_summary)

        self.tbl_buffer = QTableWidget(0, 3)
        self.tbl_buffer.setHorizontalHeaderLabels(["Categoria", "Nome / Detalhe", "Dist. (m)"])
        self.tbl_buffer.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_buffer.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_buffer.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_buffer.verticalHeader().setVisible(False)
        b_header = self.tbl_buffer.horizontalHeader()
        b_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        b_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        b_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        buf_layout.addWidget(self.tbl_buffer, 1)

        layout.addWidget(grp_buf, 1)
        return tab

    def _build_xray_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(4, 6, 4, 4)
        layout.setSpacing(6)

        row1 = QHBoxLayout()
        self.btn_xray_map_click = QPushButton("Clicar no Mapa (Ponto)")
        self.btn_xray_map_click.setCheckable(True)
        self.btn_xray_polygon = QPushButton("Analisar Polígono Ativo (CAR/Área)")
        row1.addWidget(self.btn_xray_map_click, 1)
        row1.addWidget(self.btn_xray_polygon, 1)
        layout.addLayout(row1)

        self.btn_xray_from_loc = QPushButton("Usar Local Selecionado (Municípios & Entorno)")
        layout.addWidget(self.btn_xray_from_loc)

        self.lbl_xray_status = QLabel("Clique no mapa ou selecione um polígono CAR/área para cruzar 20 camadas.")
        self.lbl_xray_status.setWordWrap(True)
        layout.addWidget(self.lbl_xray_status)

        self.txt_xray_report = QTextEdit()
        self.txt_xray_report.setReadOnly(True)
        self.txt_xray_report.setPlaceholderText(
            "A triagem ambiental (UCs, Amortecimento, Cavidades, Rios PP, PAEs, Áreas Contaminadas, Bioma, URA/URFBio) aparecerá aqui..."
        )
        layout.addWidget(self.txt_xray_report, 1)

        out_row = QHBoxLayout()
        self.btn_xray_pdf = QPushButton("Gerar Dossiê Ambiental PDF")
        self.btn_xray_copy = QPushButton("Copiar")
        self.btn_xray_export = QPushButton("Exportar (.html/.txt)")
        self.btn_xray_pdf.setEnabled(False)
        self.btn_xray_copy.setEnabled(False)
        self.btn_xray_export.setEnabled(False)
        out_row.addWidget(self.btn_xray_pdf, 1)
        out_row.addWidget(self.btn_xray_copy)
        out_row.addWidget(self.btn_xray_export)
        layout.addLayout(out_row)
        return tab

    def _build_filters_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(4, 6, 4, 4)
        layout.setSpacing(6)

        active_row = QHBoxLayout()
        self.lbl_active_layer = QLabel("Camada ativa: nenhuma")
        self.btn_sync_active = QPushButton("Sincronizar")
        active_row.addWidget(self.lbl_active_layer, 1)
        active_row.addWidget(self.btn_sync_active)
        layout.addLayout(active_row)

        layout.addWidget(QLabel("Expressão de filtro (subsetString / SQL):"))
        self.txt_subset = QTextEdit()
        self.txt_subset.setMaximumHeight(85)
        self.txt_subset.setPlaceholderText("Ex.: categoria = 'Parque Estadual'")
        layout.addWidget(self.txt_subset)

        apply_row = QHBoxLayout()
        self.btn_apply_filter = QPushButton("Aplicar Filtro")
        self.btn_clear_filter = QPushButton("Limpar Filtro")
        apply_row.addWidget(self.btn_apply_filter)
        apply_row.addWidget(self.btn_clear_filter)
        layout.addLayout(apply_row)

        layout.addWidget(QLabel("Presets salvos:"))
        self.lst_presets = QListWidget()
        layout.addWidget(self.lst_presets, 1)

        preset_row = QHBoxLayout()
        self.btn_save_preset = QPushButton("Salvar Preset")
        self.btn_apply_preset = QPushButton("Aplicar Preset")
        self.btn_delete_preset = QPushButton("Excluir")
        preset_row.addWidget(self.btn_save_preset)
        preset_row.addWidget(self.btn_apply_preset)
        preset_row.addWidget(self.btn_delete_preset)
        layout.addLayout(preset_row)
        return tab

    def _build_style_layout_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(4, 6, 4, 4)
        layout.setSpacing(8)

        grp_style = QGroupBox("Estilização Automática (WFS)")
        s_layout = QVBoxLayout(grp_style)
        self.lbl_style_layer = QLabel("Camada ativa: nenhuma")
        s_layout.addWidget(self.lbl_style_layer)

        field_row = QHBoxLayout()
        field_row.addWidget(QLabel("Campo:"))
        self.cmb_style_field = QComboBox()
        self.cmb_style_field.addItem("Automático (melhor atributo)", "")
        field_row.addWidget(self.cmb_style_field, 1)
        s_layout.addLayout(field_row)

        self.btn_auto_style = QPushButton("Categorizar Cores Automaticamente")
        s_layout.addWidget(self.btn_auto_style)
        layout.addWidget(grp_style)

        grp_print = QGroupBox("Prancha Rápida A4 (PDF / PNG)")
        p_layout = QFormLayout(grp_print)
        self.txt_layout_title = QLineEdit("Mapa Ambiental - Minas Gerais")
        self.txt_layout_subtitle = QLineEdit("IDE-Sisema MG / SEMAD")
        p_layout.addRow("Título:", self.txt_layout_title)
        p_layout.addRow("Subtítulo:", self.txt_layout_subtitle)

        export_row = QHBoxLayout()
        self.btn_export_pdf = QPushButton("Exportar Prancha PDF")
        self.btn_export_png = QPushButton("Exportar Imagem PNG")
        export_row.addWidget(self.btn_export_pdf)
        export_row.addWidget(self.btn_export_png)
        p_layout.addRow(export_row)

        layout.addWidget(grp_print)
        layout.addStretch(1)
        return tab

    def _connect_signals(self) -> None:
        self.btn_test_health.clicked.connect(self.check_health)
        self.btn_refresh_catalog.clicked.connect(lambda: self.load_catalog(force_refresh=True))

        self.txt_search_layer.textChanged.connect(self._apply_catalog_filter)
        self.cmb_group.currentIndexChanged.connect(self._on_group_changed)
        self.cmb_subgroup.currentIndexChanged.connect(self._apply_catalog_filter)
        self.chk_geotiff_only.toggled.connect(self._apply_catalog_filter)
        self.tbl_layers.itemSelectionChanged.connect(self._update_metadata_preview)

        self.btn_add_mg_limit.clicked.connect(self._add_mg_boundary)
        self.btn_add_topo.clicked.connect(lambda: self._load_xyz_basemap("Mapa Topo (Esri)", TOPO_XYZ_URI))
        self.btn_add_sat.clicked.connect(lambda: self._load_xyz_basemap("Satélite (Esri)", ESRI_SAT_XYZ_URI))
        self.btn_add_wms.clicked.connect(self._add_selected_wms)
        self.btn_add_wfs.clicked.connect(self._add_selected_wfs)
        self.btn_add_geotiff.clicked.connect(self._add_selected_geotiff)
        self.btn_export_clip.clicked.connect(self._export_active_layer_clip)

        self.btn_pick_loc_map.toggled.connect(self._toggle_loc_map_tool)
        self.btn_search_mun.clicked.connect(self._run_municipality_search)
        self.txt_municipality.returnPressed.connect(self._run_municipality_search)
        self.lst_locations.itemDoubleClicked.connect(lambda _: self._zoom_to_selected_location())
        self.btn_zoom_location.clicked.connect(self._zoom_to_selected_location)
        self.btn_clear_marker.clicked.connect(self._clear_marker)
        self.btn_run_buffer.clicked.connect(self._run_buffer_analysis)
        self.btn_export_buffer_csv.clicked.connect(self._export_buffer_csv)
        self.tbl_buffer.itemDoubleClicked.connect(lambda _: self._zoom_to_buffer_row())

        self.btn_xray_map_click.toggled.connect(self._toggle_xray_map_tool)
        self.btn_xray_polygon.clicked.connect(self._run_xray_on_active_polygon)
        self.btn_xray_from_loc.clicked.connect(self._run_xray_from_selected_location)
        self.btn_xray_pdf.clicked.connect(self._export_xray_dossier_pdf)
        self.btn_xray_copy.clicked.connect(self._copy_xray_summary)
        self.btn_xray_export.clicked.connect(self._export_xray_report)

        self.btn_sync_active.clicked.connect(self._refresh_active_layer_label)
        self.btn_apply_filter.clicked.connect(self._apply_subset_filter)
        self.btn_clear_filter.clicked.connect(self._clear_subset_filter)
        self.btn_save_preset.clicked.connect(self._save_preset)
        self.btn_apply_preset.clicked.connect(self._apply_selected_preset)
        self.btn_delete_preset.clicked.connect(self._delete_selected_preset)
        self.lst_presets.itemDoubleClicked.connect(lambda _: self._apply_selected_preset())

        self.btn_auto_style.clicked.connect(self._run_auto_style)
        self.btn_export_pdf.clicked.connect(lambda: self._export_layout_file("pdf"))
        self.btn_export_png.clicked.connect(lambda: self._export_layout_file("png"))

        if self.iface is not None:
            self.iface.currentLayerChanged.connect(self._on_current_layer_changed)

    def _on_current_layer_changed(self, _layer=None) -> None:
        self._refresh_active_layer_label()

    def _track_worker(self, worker: QThread) -> None:
        self._workers.append(worker)
        worker.finished.connect(lambda: self._workers.remove(worker) if worker in self._workers else None)
        worker.start()

    # ------------------------------------------------------------------
    # Health & Catalog
    # ------------------------------------------------------------------
    def check_health(self) -> None:
        self.lbl_status.setText("Status: verificando...")
        self.btn_test_health.setEnabled(False)
        worker = HealthWorker()
        worker.finished_ok.connect(self._on_health_finished)
        self._track_worker(worker)

    def _on_health_finished(self, ok: bool, msg: str) -> None:
        self.btn_test_health.setEnabled(True)
        color = "#15803d" if ok else "#b91c1c"
        self.lbl_status.setText(f'Status: <span style="color:{color}; font-weight:600;">{msg}</span>')

    def load_catalog(self, force_refresh: bool = False) -> None:
        self.btn_refresh_catalog.setEnabled(False)
        self.lbl_count.setText("Carregando catálogo IDE-Sisema...")
        worker = CatalogWorker(self.catalog_cache_path, force_refresh=force_refresh)
        worker.finished_ok.connect(self._on_catalog_loaded)
        worker.failed.connect(self._on_catalog_failed)
        self._track_worker(worker)

    def _on_catalog_loaded(self, layers: List[SisemaLayer], source: str) -> None:
        self.btn_refresh_catalog.setEnabled(True)
        self._all_layers = sorted(layers, key=lambda item: item.display_name.lower())

        groups = sorted({item.group for item in self._all_layers if item.group})
        self.cmb_group.blockSignals(True)
        self.cmb_group.clear()
        self.cmb_group.addItem(f"Todos os grupos ({len(groups)})", "")
        for grp in groups:
            self.cmb_group.addItem(grp, grp)
        self.cmb_group.blockSignals(False)

        self._populate_subgroups()
        self._apply_catalog_filter()

        source_text = {
            "online": "online",
            "cache": "cache local",
            "cache_fallback": "cache local (fallback offline)",
        }.get(source, source)
        self.lbl_count.setText(f"{len(self._filtered_layers)} de {len(self._all_layers)} camadas ({source_text})")

    def _on_catalog_failed(self, err: str) -> None:
        self.btn_refresh_catalog.setEnabled(True)
        self.lbl_count.setText("Erro ao carregar catálogo")
        self.iface.messageBar().pushMessage(
            "IDE-Sisema MG Browser",
            f"Falha ao carregar catálogo: {err}",
            level=Qgis.MessageLevel.Warning,
            duration=6,
        )

    def _on_group_changed(self) -> None:
        self._populate_subgroups()
        self._apply_catalog_filter()

    def _populate_subgroups(self) -> None:
        selected_group = self.cmb_group.currentData() or ""
        subs = sorted(
            {
                item.subgroup
                for item in self._all_layers
                if item.subgroup and (not selected_group or item.group == selected_group)
            }
        )
        self.cmb_subgroup.blockSignals(True)
        self.cmb_subgroup.clear()
        self.cmb_subgroup.addItem("Todos os subgrupos", "")
        for sub in subs:
            self.cmb_subgroup.addItem(sub, sub)
        self.cmb_subgroup.blockSignals(False)

    def _apply_catalog_filter(self) -> None:
        term = self.txt_search_layer.text().strip().lower()
        selected_group = self.cmb_group.currentData() or ""
        selected_sub = self.cmb_subgroup.currentData() or ""
        geotiff_only = self.chk_geotiff_only.isChecked()

        filtered: List[SisemaLayer] = []
        for layer in self._all_layers:
            if selected_group and layer.group != selected_group:
                continue
            if selected_sub and layer.subgroup != selected_sub:
                continue
            if geotiff_only and not layer.has_geotiff:
                continue
            if term:
                haystack = " ".join(
                    [layer.display_name, layer.group, layer.subgroup, layer.wms_name, layer.wfs_typename]
                ).lower()
                if term not in haystack:
                    continue
            filtered.append(layer)

        self._filtered_layers = filtered
        self.tbl_layers.setRowCount(len(filtered))
        for row, layer in enumerate(filtered):
            self.tbl_layers.setItem(row, 0, QTableWidgetItem(layer.display_name))
            self.tbl_layers.setItem(row, 1, QTableWidgetItem(layer.group))
            self.tbl_layers.setItem(row, 2, QTableWidgetItem(layer.services_label))

        self.lbl_count.setText(f"{len(filtered)} de {len(self._all_layers)} camadas")
        self._update_metadata_preview()

    def _selected_layer(self) -> Optional[SisemaLayer]:
        row = self.tbl_layers.currentRow()
        if 0 <= row < len(self._filtered_layers):
            return self._filtered_layers[row]
        return None

    def _update_metadata_preview(self) -> None:
        layer = self._selected_layer()
        if not layer:
            self.txt_meta.clear()
            self.btn_add_geotiff.setEnabled(False)
            return
        self.btn_add_geotiff.setEnabled(layer.has_geotiff)
        fields_txt = ", ".join(layer.fields[:12]) if layer.fields else "Não informado"
        if len(layer.fields) > 12:
            fields_txt += f" (+{len(layer.fields) - 12})"
        lines = [
            f"Nome: {layer.display_name}",
            f"Grupo: {layer.group} | Subgrupo: {layer.subgroup or '-'}",
            f"WMS: {layer.wms_name or '-'} | WFS: {layer.full_wfs_typename or '-'} | SRC: {DEFAULT_CRS}",
            f"Campos: {fields_txt}",
        ]
        self.txt_meta.setPlainText("\n".join(lines))

    # ------------------------------------------------------------------
    # Layer Loading & Export
    # ------------------------------------------------------------------
    def _ensure_mg_crs_if_empty(self) -> None:
        project = QgsProject.instance()
        if project.count() == 0:
            mg_crs = QgsCoordinateReferenceSystem(DEFAULT_CRS)
            if mg_crs.isValid():
                project.setCrs(mg_crs)
                canvas = self.iface.mapCanvas()
                if canvas is not None:
                    canvas.setDestinationCrs(mg_crs)
            self._zoom_to_mg()

    def _zoom_to_mg(self) -> None:
        canvas = self.iface.mapCanvas()
        if canvas is None:
            return
        rect = QgsRectangle(*MG_EXTENT)
        src_crs = QgsCoordinateReferenceSystem(DEFAULT_CRS)
        dst_crs = canvas.mapSettings().destinationCrs()
        if src_crs.isValid() and dst_crs.isValid() and src_crs != dst_crs:
            rect = QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance()).transformBoundingBox(rect)
        canvas.setExtent(rect)
        canvas.refresh()

    def _add_mg_boundary(self) -> None:
        mg_layer = next(
            (item for item in self._all_layers if "unidade_federacao_pol" in item.wms_name.lower()),
            None,
        )
        if mg_layer is None:
            mg_layer = SisemaLayer(
                id=104,
                display_name="Limite de Minas Gerais",
                group="Limites",
                subgroup="",
                wms_name="ide_1101_mg_unidade_federacao_pol",
                wms_url="https://geoserver.meioambiente.mg.gov.br/master/IDE/wms",
                wfs_typename="ide_1101_mg_unidade_federacao_pol",
            )
        self._load_wms_layer(mg_layer)

    def _load_xyz_basemap(self, title: str, uri: str) -> None:
        project = QgsProject.instance()
        if project.mapLayersByName(title):
            self._zoom_to_mg()
            return
        was_empty = project.count() == 0
        rlayer = QgsRasterLayer(uri, title, "wms")
        if not rlayer.isValid():
            self.iface.messageBar().pushMessage(
                "IDE-Sisema MG Browser",
                f"Não foi possível carregar '{title}'.",
                level=Qgis.MessageLevel.Warning,
                duration=5,
            )
            return
        project.addMapLayer(rlayer, False)
        project.layerTreeRoot().insertLayer(-1, rlayer)
        if was_empty:
            self._ensure_mg_crs_if_empty()
        self.iface.messageBar().pushMessage(
            "IDE-Sisema MG Browser",
            f"Mapa base carregado: {title}",
            level=Qgis.MessageLevel.Success,
            duration=3,
        )

    def _add_selected_wms(self) -> None:
        layer = self._selected_layer()
        if not layer:
            return
        if not layer.has_wms:
            QMessageBox.information(self, "IDE-Sisema MG", "Esta camada não possui serviço WMS.")
            return
        self._load_wms_layer(layer)

    def _load_wms_layer(self, layer: SisemaLayer) -> None:
        self._ensure_mg_crs_if_empty()
        uri = build_wms_uri(layer)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            rlayer = QgsRasterLayer(uri, layer.display_name, "wms")
        finally:
            QApplication.restoreOverrideCursor()
        if not rlayer.isValid():
            self.iface.messageBar().pushMessage(
                "IDE-Sisema MG Browser",
                f"Não foi possível carregar WMS '{layer.display_name}'.",
                level=Qgis.MessageLevel.Warning,
                duration=6,
            )
            return
        QgsProject.instance().addMapLayer(rlayer)
        self.iface.messageBar().pushMessage(
            "IDE-Sisema MG Browser",
            f"WMS carregado: {layer.display_name}",
            level=Qgis.MessageLevel.Success,
            duration=3,
        )

    def _add_selected_wfs(self) -> None:
        layer = self._selected_layer()
        if not layer:
            return
        if not layer.has_wfs:
            QMessageBox.information(self, "IDE-Sisema MG", "Esta camada não possui serviço WFS.")
            return
        self._ensure_mg_crs_if_empty()
        uri = build_wfs_uri(layer, restrict_to_bbox=self.chk_bbox_only.isChecked())
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            vlayer = QgsVectorLayer(uri, layer.display_name, "WFS")
        finally:
            QApplication.restoreOverrideCursor()
        if not vlayer.isValid():
            self.iface.messageBar().pushMessage(
                "IDE-Sisema MG Browser",
                f"Não foi possível carregar WFS '{layer.display_name}'.",
                level=Qgis.MessageLevel.Warning,
                duration=6,
            )
            return
        vlayer.setMapTipTemplate(build_map_tip_html(layer, vlayer.fields().names()))
        QgsProject.instance().addMapLayer(vlayer)
        map_tips_action = getattr(self.iface, "actionMapTips", lambda: None)()
        if map_tips_action is not None and not map_tips_action.isChecked():
            map_tips_action.trigger()
        self.iface.messageBar().pushMessage(
            "IDE-Sisema MG Browser",
            f"WFS carregado: {layer.display_name} (passe o mouse para ver atributos)",
            level=Qgis.MessageLevel.Success,
            duration=4,
        )

    def _add_selected_geotiff(self) -> None:
        layer = self._selected_layer()
        if not layer or not layer.has_geotiff:
            return
        self._ensure_mg_crs_if_empty()
        uri = build_vsicurl_uri(layer)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            rlayer = QgsRasterLayer(uri, f"{layer.display_name} (GeoTIFF)", "gdal")
        finally:
            QApplication.restoreOverrideCursor()
        if not rlayer.isValid():
            self.iface.messageBar().pushMessage(
                "IDE-Sisema MG Browser",
                f"Não foi possível abrir o GeoTIFF via streaming para '{layer.display_name}'.",
                level=Qgis.MessageLevel.Warning,
                duration=6,
            )
            return
        QgsProject.instance().addMapLayer(rlayer)
        self.iface.messageBar().pushMessage(
            "IDE-Sisema MG Browser",
            f"Raster GeoTIFF carregado via streaming: {layer.display_name}",
            level=Qgis.MessageLevel.Success,
            duration=4,
        )

    def _export_active_layer_clip(self) -> None:
        layer = self.iface.activeLayer()
        if not isinstance(layer, QgsVectorLayer):
            QMessageBox.information(
                self,
                "IDE-Sisema MG",
                "Selecione uma camada vetorial (WFS) no painel de Camadas do QGIS para exportar.",
            )
            return

        default_name = f"{layer.name().replace(' ', '_')}_recorte.gpkg"
        out_path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Exportar recorte da extensão visível",
            default_name,
            "GeoPackage (*.gpkg);;AutoCAD DXF (*.dxf);;Excel (*.xlsx);;Google Earth KML (*.kml)",
        )
        if not out_path:
            return
        ext_map = {"dxf": ".dxf", "xlsx": ".xlsx", "kml": ".kml", "gpkg": ".gpkg"}
        if not os.path.splitext(out_path)[1]:
            chosen_ext = ".gpkg"
            low_flt = selected_filter.lower()
            for key, suffix in ext_map.items():
                if key in low_flt:
                    chosen_ext = suffix
                    break
            out_path = f"{out_path}{chosen_ext}"

        canvas = self.iface.mapCanvas()
        ok, err_msg = export_vector_clip(
            layer=layer,
            extent=canvas.extent(),
            extent_crs=canvas.mapSettings().destinationCrs(),
            output_path=out_path,
            project=QgsProject.instance(),
        )
        if not ok:
            QMessageBox.warning(self, "Erro ao exportar", f"Falha ao salvar recorte: {err_msg}")
            return

        if out_path.lower().endswith((".gpkg", ".kml")):
            reply = QMessageBox.question(
                self,
                "Recorte salvo",
                f"Arquivo salvo em:\n{out_path}\n\nDeseja carregar o arquivo no projeto?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Yes:
                offline_layer = QgsVectorLayer(out_path, f"{layer.name()} (Recorte)", "ogr")
                if offline_layer.isValid():
                    QgsProject.instance().addMapLayer(offline_layer)
        else:
            self.iface.messageBar().pushMessage(
                "IDE-Sisema MG Browser",
                f"Recorte exportado: {out_path}",
                level=Qgis.MessageLevel.Success,
                duration=5,
            )

    # ------------------------------------------------------------------
    # Municipalities & Environmental Radius Analysis
    # ------------------------------------------------------------------
    def _toggle_loc_map_tool(self, checked: bool) -> None:
        canvas = self.iface.mapCanvas()
        if canvas is None:
            return
        if checked:
            if self.btn_xray_map_click.isChecked():
                self.btn_xray_map_click.setChecked(False)
            self._prev_map_tool = canvas.mapTool()
            if self._loc_map_tool is None:
                self._loc_map_tool = QgsMapToolEmitPoint(canvas)
                self._loc_map_tool.canvasClicked.connect(self._on_loc_canvas_clicked)
            canvas.setMapTool(self._loc_map_tool)
            self.lst_locations.clear()
            self.lst_locations.addItem("Clique em qualquer local de MG no mapa...")
        else:
            if self._loc_map_tool is not None and canvas.mapTool() == self._loc_map_tool:
                if self._prev_map_tool is not None:
                    canvas.setMapTool(self._prev_map_tool)
                else:
                    canvas.unsetMapTool(self._loc_map_tool)

    def _on_loc_canvas_clicked(self, point, _button) -> None:
        canvas = self.iface.mapCanvas()
        if canvas is None:
            return
        src_crs = canvas.mapSettings().destinationCrs()
        crs_4674 = QgsCoordinateReferenceSystem(DEFAULT_CRS)
        pt_click = QgsPointXY(point)
        pt_4674 = pt_click
        if src_crs.isValid() and crs_4674.isValid() and src_crs != crs_4674:
            pt_4674 = QgsCoordinateTransform(src_crs, crs_4674, QgsProject.instance()).transform(pt_click)

        self._place_marker(pt_click)
        self.btn_pick_loc_map.setChecked(False)
        self.lst_locations.clear()
        self.lst_locations.addItem("Identificando município e bacia hidrográfica...")

        worker = ReverseIdentifyWorker(pt_4674.x(), pt_4674.y())
        worker.finished_ok.connect(self._on_reverse_loc_finished)
        worker.failed.connect(self._on_loc_failed)
        self._track_worker(worker)

    def _on_reverse_loc_finished(self, res: LocationResult) -> None:
        self.lst_locations.clear()
        if res.municipality:
            self.txt_municipality.setText(res.municipality)
        self._location_results = [res]
        self.lst_locations.addItem(QListWidgetItem(res.label))
        self.lst_locations.setCurrentRow(0)

    def _run_municipality_search(self) -> None:
        query = self.txt_municipality.text().strip()
        if not query:
            QMessageBox.information(self, "Municípios MG", "Digite o nome do município.")
            return
        self.btn_search_mun.setEnabled(False)
        self.lst_locations.clear()
        self.lst_locations.addItem("Buscando município em Minas Gerais...")
        worker = MunicipalitySearchWorker(query)
        worker.finished_ok.connect(self._on_municipality_results)
        worker.failed.connect(self._on_loc_failed)
        self._track_worker(worker)

    def _on_municipality_results(self, results: List[LocationResult]) -> None:
        self.btn_search_mun.setEnabled(True)
        self._location_results = results
        self.lst_locations.clear()
        if not results:
            self.lst_locations.addItem("Nenhum município encontrado.")
            return
        for res in results:
            self.lst_locations.addItem(QListWidgetItem(res.label))
        self.lst_locations.setCurrentRow(0)

    def _on_loc_failed(self, err: str) -> None:
        self.btn_search_mun.setEnabled(True)
        self.lst_locations.clear()
        self.lst_locations.addItem(f"Erro na consulta: {err}")

    def _zoom_to_selected_location(self) -> None:
        row = self.lst_locations.currentRow()
        if not (0 <= row < len(self._location_results)):
            return
        res = self._location_results[row]
        canvas = self.iface.mapCanvas()
        if canvas is None:
            return

        if res.geometry is None and res.geocodigo:
            info = fetch_municipality_geometry(res.geocodigo)
            if info:
                res.geometry = info["geometry"]
                res.bbox = info["bbox"]
                res.lon = info["lon"]
                res.lat = info["lat"]

        crs_4674 = QgsCoordinateReferenceSystem(DEFAULT_CRS)
        dst_crs = canvas.mapSettings().destinationCrs()
        if res.geometry:
            hl = create_highlight_layer(res.geometry, f"Município: {res.municipality}")
            if hl is not None and hl.isValid():
                QgsProject.instance().addMapLayer(hl)

        if res.bbox:
            minx, miny, maxx, maxy = res.bbox
            rect = QgsRectangle(minx, miny, maxx, maxy)
        else:
            rect = QgsRectangle(res.lon - 0.015, res.lat - 0.015, res.lon + 0.015, res.lat + 0.015)

        if crs_4674.isValid() and dst_crs.isValid() and crs_4674 != dst_crs:
            rect = QgsCoordinateTransform(crs_4674, dst_crs, QgsProject.instance()).transformBoundingBox(rect)
        rect.scale(1.15)
        canvas.setExtent(rect)
        canvas.refresh()

        pt = QgsPointXY(res.lon, res.lat)
        if crs_4674.isValid() and dst_crs.isValid() and crs_4674 != dst_crs:
            pt = QgsCoordinateTransform(crs_4674, dst_crs, QgsProject.instance()).transform(pt)
        self._place_marker(pt)

    def _place_marker(self, pt: QgsPointXY) -> None:
        canvas = self.iface.mapCanvas()
        if canvas is None:
            return
        self._clear_marker()
        marker = QgsVertexMarker(canvas)
        marker.setCenter(pt)
        marker.setColor(QColor("#dc2626"))
        marker.setIconSize(14)
        marker.setIconType(QgsVertexMarker.IconType.ICON_CROSS)
        marker.setPenWidth(3)
        self._marker = marker

    def _clear_marker(self) -> None:
        if self._marker is not None:
            canvas = self.iface.mapCanvas()
            if canvas is not None:
                canvas.scene().removeItem(self._marker)
            self._marker = None

    def _get_analysis_center(self) -> Optional[tuple]:
        row = self.lst_locations.currentRow()
        if 0 <= row < len(self._location_results):
            res = self._location_results[row]
            if res.lon != 0.0 or res.lat != 0.0:
                return res.lon, res.lat, res.municipality or res.label
        canvas = self.iface.mapCanvas()
        if canvas is None:
            return None
        center = canvas.center()
        src_crs = canvas.mapSettings().destinationCrs()
        dst_crs = QgsCoordinateReferenceSystem(DEFAULT_CRS)
        if src_crs.isValid() and dst_crs.isValid() and src_crs != dst_crs:
            center = QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance()).transform(center)
        return center.x(), center.y(), "Centro do mapa"

    def _run_buffer_analysis(self) -> None:
        targets = [(lbl, tp) for chk, lbl, tp in self._buffer_checks if chk.isChecked()]
        if not targets:
            QMessageBox.information(self, "Entorno Ambiental", "Marque ao menos uma categoria.")
            return
        center_info = self._get_analysis_center()
        if center_info is None:
            return
        lon, lat, center_label = center_info
        radius_m = float(self.cmb_radius.currentData() or 5000)

        buf_layer = create_geodesic_buffer_layer(lon, lat, radius_m, f"Raio {int(radius_m)}m - {center_label}")
        QgsProject.instance().addMapLayer(buf_layer)

        canvas = self.iface.mapCanvas()
        if canvas is not None:
            rect = buf_layer.extent()
            src_crs = QgsCoordinateReferenceSystem(DEFAULT_CRS)
            dst_crs = canvas.mapSettings().destinationCrs()
            if src_crs.isValid() and dst_crs.isValid() and src_crs != dst_crs:
                rect = QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance()).transformBoundingBox(rect)
            rect.scale(1.15)
            canvas.setExtent(rect)
            canvas.refresh()

        self.btn_run_buffer.setEnabled(False)
        self.btn_export_buffer_csv.setEnabled(False)
        self.lbl_buffer_summary.setText(f"Consultando {len(targets)} camada(s) no raio de {int(radius_m)} m...")
        self.tbl_buffer.setRowCount(0)

        worker = BufferAnalysisWorker(targets, lon, lat, radius_m)
        worker.finished_ok.connect(self._on_buffer_finished)
        worker.failed.connect(self._on_buffer_failed)
        self._track_worker(worker)

    def _on_buffer_finished(self, rows: list, counts: dict) -> None:
        self.btn_run_buffer.setEnabled(True)
        self._buffer_results = rows
        self.btn_export_buffer_csv.setEnabled(bool(rows))
        summary_parts = [f"{k}: {v}" for k, v in counts.items()]
        self.lbl_buffer_summary.setText(f"Total encontrado: {len(rows)} | " + " • ".join(summary_parts))

        self.tbl_buffer.setRowCount(len(rows))
        for idx, item in enumerate(rows):
            desc = item["name"] if item["detail"] == "-" else f"{item['name']} ({item['detail']})"
            self.tbl_buffer.setItem(idx, 0, QTableWidgetItem(str(item["category"])))
            self.tbl_buffer.setItem(idx, 1, QTableWidgetItem(desc))
            self.tbl_buffer.setItem(idx, 2, QTableWidgetItem(f"{item['distance_m']:.0f}"))

    def _on_buffer_failed(self, err: str) -> None:
        self.btn_run_buffer.setEnabled(True)
        self.lbl_buffer_summary.setText(f"Erro na análise de entorno: {err}")

    def _zoom_to_buffer_row(self) -> None:
        row = self.tbl_buffer.currentRow()
        if not (0 <= row < len(self._buffer_results)):
            return
        item = self._buffer_results[row]
        canvas = self.iface.mapCanvas()
        if canvas is None:
            return
        pt = QgsPointXY(float(item["lon"]), float(item["lat"]))
        src_crs = QgsCoordinateReferenceSystem(DEFAULT_CRS)
        dst_crs = canvas.mapSettings().destinationCrs()
        if src_crs.isValid() and dst_crs.isValid() and src_crs != dst_crs:
            pt = QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance()).transform(pt)
        delta = 0.005 if dst_crs.isGeographic() else 500.0
        canvas.setExtent(QgsRectangle(pt.x() - delta, pt.y() - delta, pt.x() + delta, pt.y() + delta))
        canvas.refresh()

    def _export_buffer_csv(self) -> None:
        if not self._buffer_results:
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar Entorno Ambiental (CSV)",
            "entorno_ambiental_mg.csv",
            "CSV (*.csv)",
        )
        if not out_path:
            return
        if not out_path.lower().endswith(".csv"):
            out_path = f"{out_path}.csv"
        export_buffer_results_csv(self._buffer_results, out_path)
        self.iface.messageBar().pushMessage(
            "IDE-Sisema MG Browser",
            f"CSV exportado: {out_path}",
            level=Qgis.MessageLevel.Success,
            duration=4,
        )

    # ------------------------------------------------------------------
    # Environmental Screening (DN 217 / 20 layers)
    # ------------------------------------------------------------------
    def _toggle_xray_map_tool(self, checked: bool) -> None:
        canvas = self.iface.mapCanvas()
        if canvas is None:
            return
        if checked:
            if self.btn_pick_loc_map.isChecked():
                self.btn_pick_loc_map.setChecked(False)
            self._prev_map_tool = canvas.mapTool()
            if self._xray_map_tool is None:
                self._xray_map_tool = QgsMapToolEmitPoint(canvas)
                self._xray_map_tool.canvasClicked.connect(self._on_xray_canvas_clicked)
            canvas.setMapTool(self._xray_map_tool)
            self.lbl_xray_status.setText("Modo Triagem ativo: clique no ponto/empreendimento no mapa...")
        else:
            if self._xray_map_tool is not None and canvas.mapTool() == self._xray_map_tool:
                if self._prev_map_tool is not None:
                    canvas.setMapTool(self._prev_map_tool)
                else:
                    canvas.unsetMapTool(self._xray_map_tool)

    def _on_xray_canvas_clicked(self, point, _button) -> None:
        canvas = self.iface.mapCanvas()
        if canvas is None:
            return
        pt = QgsPointXY(point)
        src_crs = canvas.mapSettings().destinationCrs()
        dst_crs = QgsCoordinateReferenceSystem(DEFAULT_CRS)
        if src_crs.isValid() and dst_crs.isValid() and src_crs != dst_crs:
            pt = QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance()).transform(pt)
        self._place_marker(QgsPointXY(point))
        self.btn_xray_map_click.setChecked(False)
        self._start_xray_worker(lon=pt.x(), lat=pt.y(), header_label="Triagem Ambiental — Ponto Clicado")

    def _run_xray_on_active_polygon(self) -> None:
        layer = self.iface.activeLayer()
        info = extract_active_polygon_4674(layer, QgsProject.instance()) if layer is not None else None
        if info is None:
            QMessageBox.information(
                self,
                "Triagem DN 217",
                "Selecione uma camada vetorial de polígono (ex.: imóvel CAR ou área do projeto) no painel de Camadas.",
            )
            return
        self._start_xray_worker(
            lon=float(info["lon"]),
            lat=float(info["lat"]),
            bbox_4674=info["bbox_4674"],
            area_ha=float(info["area_ha"]),
            header_label=f"Triagem Ambiental — {info['name']}",
        )

    def _run_xray_from_selected_location(self) -> None:
        row = self.lst_locations.currentRow()
        if not (0 <= row < len(self._location_results)):
            QMessageBox.information(
                self,
                "Triagem DN 217",
                "Identifique ou selecione um local na aba 'Municípios & Entorno' primeiro.",
            )
            return
        res = self._location_results[row]
        if res.lon == 0.0 and res.lat == 0.0 and res.geocodigo:
            info = fetch_municipality_geometry(res.geocodigo)
            if info:
                res.lon = info["lon"]
                res.lat = info["lat"]
        self._start_xray_worker(
            lon=res.lon,
            lat=res.lat,
            header_label=f"Triagem Ambiental — {res.municipality or res.label}",
        )

    def _start_xray_worker(
        self,
        lon: float,
        lat: float,
        bbox_4674=None,
        area_ha: Optional[float] = None,
        header_label: str = "",
    ) -> None:
        self.btn_xray_polygon.setEnabled(False)
        self.btn_xray_from_loc.setEnabled(False)
        self.btn_xray_pdf.setEnabled(False)
        self.btn_xray_copy.setEnabled(False)
        self.btn_xray_export.setEnabled(False)
        self.lbl_xray_status.setText("Consultando 20 camadas ambientais do IDE-Sisema MG...")

        worker = EnvXrayWorker(
            lon=lon,
            lat=lat,
            bbox_4674=bbox_4674,
            area_ha=area_ha,
            header_label=header_label,
        )
        worker.finished_ok.connect(self._on_xray_finished)
        worker.failed.connect(self._on_xray_failed)
        self._track_worker(worker)

    def _on_xray_finished(self, xray: dict, header_label: str) -> None:
        self.btn_xray_polygon.setEnabled(True)
        self.btn_xray_from_loc.setEnabled(True)
        plain, html_doc = format_environmental_report(xray, header_label=header_label)
        self._last_xray = xray
        self._last_xray_header = header_label
        self._xray_plain_text = plain
        self._xray_html_text = html_doc
        self.txt_xray_report.setHtml(html_doc)
        self.btn_xray_pdf.setEnabled(True)
        self.btn_xray_copy.setEnabled(True)
        self.btn_xray_export.setEnabled(True)
        self.lbl_xray_status.setText("Triagem concluída.")

    def _on_xray_failed(self, err: str) -> None:
        self.btn_xray_polygon.setEnabled(True)
        self.btn_xray_from_loc.setEnabled(True)
        self.lbl_xray_status.setText(f"Erro na triagem: {err}")

    def _export_xray_dossier_pdf(self) -> None:
        if not self._last_xray:
            return
        canvas = self.iface.mapCanvas()
        if canvas is None:
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Gerar Dossiê de Triagem Ambiental (PDF)",
            "dossie_ambiental_mg.pdf",
            "PDF (*.pdf)",
        )
        if not out_path:
            return
        if not out_path.lower().endswith(".pdf"):
            out_path = f"{out_path}.pdf"

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            ok, msg = export_environmental_dossier_pdf(
                project=QgsProject.instance(),
                xray=self._last_xray,
                map_extent=canvas.extent(),
                map_crs=canvas.mapSettings().destinationCrs(),
                layers=canvas.layers(),
                output_path=out_path,
                header_label=self._last_xray_header,
                buffer_summary=self.lbl_buffer_summary.text(),
            )
        finally:
            QApplication.restoreOverrideCursor()

        if ok:
            self.iface.messageBar().pushMessage(
                "IDE-Sisema MG Browser",
                f"Dossiê Ambiental PDF gerado: {msg}",
                level=Qgis.MessageLevel.Success,
                duration=5,
            )
        else:
            QMessageBox.warning(self, "Erro ao gerar Dossiê PDF", msg)

    def _copy_xray_summary(self) -> None:
        if not self._xray_plain_text:
            return
        QApplication.clipboard().setText(self._xray_plain_text)
        self.iface.messageBar().pushMessage(
            "IDE-Sisema MG Browser",
            "Resumo da triagem copiado para a área de transferência.",
            level=Qgis.MessageLevel.Success,
            duration=3,
        )

    def _export_xray_report(self) -> None:
        if not self._xray_html_text:
            return
        out_path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Exportar Relatório de Triagem Ambiental",
            "triagem_ambiental_mg.html",
            "HTML (*.html);;Texto (*.txt)",
        )
        if not out_path:
            return
        is_txt = out_path.lower().endswith(".txt") or "txt" in selected_filter.lower()
        content = self._xray_plain_text if is_txt else self._xray_html_text
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(content)
        self.iface.messageBar().pushMessage(
            "IDE-Sisema MG Browser",
            f"Relatório exportado: {out_path}",
            level=Qgis.MessageLevel.Success,
            duration=4,
        )

    # ------------------------------------------------------------------
    # Quick Filters, Auto-Style & Quick Layout
    # ------------------------------------------------------------------
    def _refresh_active_layer_label(self) -> None:
        layer = self.iface.activeLayer()
        if isinstance(layer, QgsVectorLayer):
            self.lbl_active_layer.setText(f"Camada ativa: {layer.name()}")
            self.txt_subset.setPlainText(layer.subsetString())
            self.lbl_style_layer.setText(f"Camada ativa: {layer.name()}")
            self.cmb_style_field.clear()
            self.cmb_style_field.addItem("Automático (melhor atributo)", "")
            for field in layer.fields():
                self.cmb_style_field.addItem(field.name(), field.name())
        else:
            self.lbl_active_layer.setText("Camada ativa: selecione uma camada vetorial")
            self.lbl_style_layer.setText("Camada ativa: selecione uma camada vetorial")
            self.cmb_style_field.clear()
            self.cmb_style_field.addItem("Automático (melhor atributo)", "")

    def _run_auto_style(self) -> None:
        layer = self.iface.activeLayer()
        if not isinstance(layer, QgsVectorLayer):
            QMessageBox.information(self, "Estilização", "Selecione uma camada vetorial ativa no QGIS.")
            return
        chosen = self.cmb_style_field.currentData() or None
        try:
            used_field, count = auto_style_vector_layer(layer, field_name=chosen)
            canvas = self.iface.mapCanvas()
            if canvas is not None:
                canvas.refresh()
            self.iface.messageBar().pushMessage(
                "IDE-Sisema MG Browser",
                f"Estilização aplicada por '{used_field}' ({count} categorias).",
                level=Qgis.MessageLevel.Success,
                duration=4,
            )
        except Exception as exc:
            QMessageBox.warning(self, "Estilização", str(exc))

    def _export_layout_file(self, fmt: str) -> None:
        canvas = self.iface.mapCanvas()
        if canvas is None or QgsProject.instance().count() == 0:
            QMessageBox.information(self, "Prancha Rápida", "Adicione ao menos uma camada ao mapa antes de exportar.")
            return
        ext = "pdf" if fmt == "pdf" else "png"
        flt = "PDF (*.pdf)" if fmt == "pdf" else "Imagem PNG (*.png)"
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            f"Salvar Prancha ({ext.upper()})",
            f"prancha_sisema_mg.{ext}",
            flt,
        )
        if not out_path:
            return
        if not out_path.lower().endswith(f".{ext}"):
            out_path = f"{out_path}.{ext}"

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            ok, msg = export_quick_layout(
                project=QgsProject.instance(),
                map_extent=canvas.extent(),
                map_crs=canvas.mapSettings().destinationCrs(),
                layers=canvas.layers(),
                output_path=out_path,
                title=self.txt_layout_title.text().strip(),
                subtitle=self.txt_layout_subtitle.text().strip(),
            )
        finally:
            QApplication.restoreOverrideCursor()

        if ok:
            self.iface.messageBar().pushMessage(
                "IDE-Sisema MG Browser",
                f"Prancha exportada: {msg}",
                level=Qgis.MessageLevel.Success,
                duration=5,
            )
        else:
            QMessageBox.warning(self, "Erro ao exportar prancha", msg)

    def _apply_subset_filter(self) -> None:
        layer = self.iface.activeLayer()
        if not isinstance(layer, QgsVectorLayer):
            QMessageBox.information(self, "Filtros", "Selecione uma camada vetorial ativa no QGIS.")
            return
        expr = self.txt_subset.toPlainText().strip()
        if not layer.setSubsetString(expr):
            QMessageBox.warning(
                self,
                "Filtro inválido",
                "A camada recusou a expressão de filtro. Verifique os nomes de campos e a sintaxe SQL.",
            )

    def _clear_subset_filter(self) -> None:
        self.txt_subset.clear()
        layer = self.iface.activeLayer()
        if isinstance(layer, QgsVectorLayer):
            layer.setSubsetString("")

    def _load_presets(self) -> None:
        if os.path.isfile(self.presets_path):
            try:
                with open(self.presets_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    self._presets = {str(k): str(v) for k, v in data.items()}
            except (OSError, ValueError) as exc:
                _LOGGER.debug("Presets read skipped: %s", exc)
                self._presets = {}
        self._refresh_presets_list()

    def _save_presets_file(self) -> None:
        os.makedirs(self.cache_dir, exist_ok=True)
        with open(self.presets_path, "w", encoding="utf-8") as fh:
            json.dump(self._presets, fh, ensure_ascii=False, indent=2)

    def _refresh_presets_list(self) -> None:
        self.lst_presets.clear()
        for name, expr in sorted(self._presets.items()):
            self.lst_presets.addItem(f"{name}: {expr}")

    def _save_preset(self) -> None:
        expr = self.txt_subset.toPlainText().strip()
        if not expr:
            QMessageBox.information(self, "Presets", "Digite uma expressão antes de salvar.")
            return
        name, ok = QInputDialog.getText(self, "Salvar Preset", "Nome do preset:")
        if ok and name.strip():
            self._presets[name.strip()] = expr
            self._save_presets_file()
            self._refresh_presets_list()

    def _apply_selected_preset(self) -> None:
        row = self.lst_presets.currentRow()
        keys = sorted(self._presets.keys())
        if 0 <= row < len(keys):
            self.txt_subset.setPlainText(self._presets[keys[row]])
            self._apply_subset_filter()

    def _delete_selected_preset(self) -> None:
        row = self.lst_presets.currentRow()
        keys = sorted(self._presets.keys())
        if 0 <= row < len(keys):
            del self._presets[keys[row]]
            self._save_presets_file()
            self._refresh_presets_list()

    def cleanup(self) -> None:
        """Stop workers, disconnect signals, and remove canvas markers/map tools on unload."""
        if self.iface is not None:
            try:
                self.iface.currentLayerChanged.disconnect(self._on_current_layer_changed)
            except (TypeError, RuntimeError) as exc:
                _LOGGER.debug("currentLayerChanged disconnect skipped: %s", exc)
        self._clear_marker()
        for tool in (self._loc_map_tool, self._xray_map_tool):
            if tool is not None and self.iface is not None:
                canvas = self.iface.mapCanvas()
                if canvas is not None and canvas.mapTool() == tool:
                    canvas.unsetMapTool(tool)
        for worker in list(self._workers):
            if worker.isRunning():
                worker.quit()
                worker.wait(1500)
