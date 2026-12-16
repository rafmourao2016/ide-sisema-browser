"""Main QGIS plugin class for IDE-Sisema MG Browser."""

from __future__ import annotations

import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QAction, QIcon

from .dock_widget import IdeSisemaDockWidget


class IdeSisemaBrowserPlugin:
    """Lifecycle controller for the IDE-Sisema MG Browser plugin."""

    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.action: QAction | None = None
        self.dock_widget: IdeSisemaDockWidget | None = None

    def initGui(self) -> None:
        icon_path = os.path.join(self.plugin_dir, "icon.svg")
        self.action = QAction(QIcon(icon_path), "IDE-Sisema MG Browser", self.iface.mainWindow())
        self.action.setCheckable(True)
        self.action.triggered.connect(self._toggle_dock)

        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToWebMenu("&IDE-Sisema MG Browser", self.action)

    def _toggle_dock(self, checked: bool) -> None:
        if self.dock_widget is None:
            self.dock_widget = IdeSisemaDockWidget(
                self.iface,
                plugin_dir=self.plugin_dir,
                parent=self.iface.mainWindow(),
            )
            self.dock_widget.visibilityChanged.connect(self._on_dock_visibility_changed)
            self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock_widget)

        if checked:
            self.dock_widget.show()
            self.dock_widget.raise_()
        else:
            self.dock_widget.hide()

    def _on_dock_visibility_changed(self, visible: bool) -> None:
        if self.action is not None:
            self.action.blockSignals(True)
            self.action.setChecked(visible)
            self.action.blockSignals(False)

    def unload(self) -> None:
        if self.action is not None:
            self.iface.removePluginWebMenu("&IDE-Sisema MG Browser", self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action.deleteLater()
            self.action = None

        if self.dock_widget is not None:
            self.dock_widget.cleanup()
            self.iface.removeDockWidget(self.dock_widget)
            self.dock_widget.deleteLater()
            self.dock_widget = None
