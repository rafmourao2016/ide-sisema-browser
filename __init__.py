"""QGIS plugin entry point for IDE-Sisema MG Browser."""


def classFactory(iface):
    """Instantiate the IDE-Sisema MG Browser plugin."""
    from .plugin import IdeSisemaBrowserPlugin

    return IdeSisemaBrowserPlugin(iface)
