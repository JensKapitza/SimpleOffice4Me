"""Generate real ReportLab SVGs without starting application background jobs."""

from importlib import import_module
from pathlib import Path
import sys
from types import ModuleType
import unittest
from xml.etree import ElementTree as ET

package = ModuleType("location_label_fixture")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "app/library")]
sys.modules[package.__name__] = package
label = import_module("location_label_fixture.location_code_label")


class LocationCodeLabelTests(unittest.TestCase):
    def test_exact_printable_code_and_both_valid_eans(self):
        for kind, code in (("code128", "BOX-12/Y"), ("ean8", "96385074"), ("ean13", "9780140328721")):
            with self.subTest(kind=kind):
                svg = ET.fromstring(label.label_svg(code, kind))
                self.assertEqual("{http://www.w3.org/2000/svg}svg", svg.tag)
                encoded_text = "".join(node.text or "" for node in svg.iter("{http://www.w3.org/2000/svg}text"))
                self.assertIn(code, "".join(encoded_text.split()))

    def test_qr_contains_graphics_for_known_canonical_text(self):
        left = label.label_svg("BOX-QR-A", "qr")
        right = label.label_svg("BOX-QR-B", "qr")
        self.assertNotEqual(left, right)
        self.assertEqual(left, label.label_svg("box-qr-a", "qr"))
        self.assertGreater(len(list(ET.fromstring(left).iter("{http://www.w3.org/2000/svg}rect"))), 20)

    def test_numeric_codes_are_never_silently_corrected(self):
        for kind, code in (("ean8", "96385075"), ("ean13", "9780140328720"), ("ean8", "BOX-123"), ("ean13", "123")):
            with self.subTest(kind=kind, code=code), self.assertRaises(ValueError):
                label.label_svg(code, kind)
        label.label_svg("9780140328720", "code128")
