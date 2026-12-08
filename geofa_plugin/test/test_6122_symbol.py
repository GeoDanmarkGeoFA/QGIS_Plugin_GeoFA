"""Offline regression tests for the web-map symbol and its regeneration."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Initialise QGIS with the same isolated profile as the other plugin tests.
from geofa_plugin.test.test_qgis_compatibility import FakeIface  # noqa: F401
from qgis.core import QgsApplication, QgsSymbolLayerUtils, QgsVectorLayer
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtSvg import QSvgRenderer

from geofa_plugin.catalogue import Catalogue, SYMBOLS_DIR
from geofa_plugin.loader import ensure_symbol_path
from tools import generate_layers

SYMBOL = "civilbeskyttelse_blaa-orange-ligebenet.svg"
URL = ("https://raw.githubusercontent.com/Geosmeden/svg_symboler/refs/heads/main/beredskab/"
       + SYMBOL)


class InspectionSymbolTests(unittest.TestCase):
    def test_generator_copies_pinned_webmap_svg_to_empty_output(self):
        webmap = {"f_table_name": "t_6122_beskyt_rum_eftersyn", "class": [
            {"symbol": URL, "size": "14", "color": "#FF0000", "expression": ""}
        ]}
        with tempfile.TemporaryDirectory() as output:
            out = Path(output)
            used = {}
            renderer, note = generate_layers.renderer_for(webmap, "MultiPoint", [], out, used)
            marker = renderer.symbol().symbolLayer(0)
            copied = out / SYMBOL
            source = generate_layers.EXTERNAL_SVGS[URL]
            self.assertEqual(note, "single symbol")
            self.assertEqual(marker.layerType(), "SvgMarker")
            self.assertEqual(Path(marker.path()).name, SYMBOL)
            self.assertEqual(copied.read_bytes(), source.read_bytes())
            self.assertEqual(copied.read_bytes(), (Path(SYMBOLS_DIR) / SYMBOL).read_bytes())
            self.assertTrue(QSvgRenderer(str(copied)).isValid())
            self.assertNotIn(URL, used.get("missing_svgs", set()))

    def test_packaged_style_renders_blue_and_orange_symbol(self):
        previous = QgsApplication.svgPaths()
        self.addCleanup(QgsApplication.setSvgPaths, previous)
        QgsApplication.setSvgPaths([])
        QgsApplication.svgPaths()  # Prime QGIS's path cache before the plugin registers its folder.
        ensure_symbol_path()
        dataset = next(d for d in Catalogue().datasets() if d.table == "t_6122_beskyt_rum_eftersyn")
        layer = QgsVectorLayer("MultiPoint?crs=EPSG:25832", dataset.title, "memory")
        message, ok = layer.loadNamedStyle(dataset.style_path)
        self.assertTrue(ok, message)
        marker = layer.renderer().symbol().symbolLayer(0)
        self.assertEqual(marker.layerType(), "SvgMarker")
        self.assertEqual(Path(marker.path()).name, SYMBOL)
        image = QgsSymbolLayerUtils.symbolPreviewIcon(layer.renderer().symbol(), QSize(100, 100)).pixmap(100, 100).toImage()
        colors = [image.pixelColor(x, y) for x in range(image.width()) for y in range(image.height())]
        self.assertTrue(any(c.alpha() > 0 and c.blue() > c.red() * 1.3 and c.blue() > c.green() * 1.2 for c in colors))
        self.assertTrue(any(c.alpha() > 0 and c.red() > c.blue() * 1.3 and c.red() > c.green() * 1.3 for c in colors))

    def test_registering_symbol_path_preserves_existing_search_paths(self):
        previous = QgsApplication.svgPaths()
        self.addCleanup(QgsApplication.setSvgPaths, previous)
        with tempfile.TemporaryDirectory() as existing:
            QgsApplication.setSvgPaths([existing])
            QgsApplication.svgPaths()  # Prime the cached paths first.
            ensure_symbol_path()
            self.assertIn(existing, QgsApplication.svgPaths())
            self.assertIn(str(SYMBOLS_DIR), QgsApplication.svgPaths())

    def test_only_the_users_own_svg_folders_are_stored(self):
        # QGIS lists the user's own folders (the setting) first, then its built-in ones
        self.addCleanup(QgsApplication.setSvgPaths, QgsApplication.svgPaths())
        built_in = QgsApplication.pkgDataPath() + "/svg/"  # spelled as QGIS lists it
        with tempfile.TemporaryDirectory() as own:
            QgsApplication.setSvgPaths([own, built_in, SYMBOLS_DIR])  # as version 1.0.0 left the setting
            ensure_symbol_path()
            self.assertEqual(QgsApplication.svgPaths()[:2], [own, SYMBOLS_DIR])
            self.assertIn(built_in, QgsApplication.svgPaths()[2:])  # QGIS still searches its own folders
            with mock.patch.object(QgsApplication, "setSvgPaths") as write:
                ensure_symbol_path()  # nothing more to do the next time
            write.assert_not_called()

    def test_older_symbol_folders_of_the_plugin_are_removed(self):
        self.addCleanup(QgsApplication.setSvgPaths, QgsApplication.svgPaths())
        old = (Path(SYMBOLS_DIR).parents[1] / "geofa_symboler").as_posix()  # 0.36's, spelled differently
        with tempfile.TemporaryDirectory() as own:
            for setting in ([own, old, SYMBOLS_DIR], [own, SYMBOLS_DIR, old]):
                QgsApplication.setSvgPaths(setting)
                ensure_symbol_path()
                self.assertEqual(QgsApplication.svgPaths()[:2], [own, SYMBOLS_DIR], setting)
                self.assertNotIn(old, QgsApplication.svgPaths(), setting)

    def test_unrecognized_svg_is_reported(self):
        with tempfile.TemporaryDirectory() as output:
            used = {}
            self.assertIsNone(generate_layers.local_svg("https://example.test/unavailable.svg", Path(output), used))
            self.assertIn("https://example.test/unavailable.svg", used["missing_svgs"])


if __name__ == "__main__":
    unittest.main()
