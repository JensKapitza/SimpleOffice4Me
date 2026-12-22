"""Browser JavaScript SBOM regression coverage."""

import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from tools.generate_sbom import build_browser_sbom, write_xml_sbom


REVISION = "a" * 40
CYCLONEDX = {"cdx": "http://cyclonedx.org/schema/bom/1.6"}
WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


class BrowserSbomTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def put(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_inventory_contains_all_script_extensions_and_exact_bytes(self):
        scripts = {
            "static/js/app.js": b"app();\r\n",
            "static/modules/shared file.MJS": b"export {};",
            "static/scripts/worker.cjs": b"use();",
            "static/service-worker.js": b"self.start();",
        }
        for name, content in scripts.items():
            self.put(name, content)
        self.put("static/js/app.js.map", b"{}")
        self.put("static/css/theme.css", b"body {}")
        self.put("desktop/index.js", b"not served from static")
        inventory = build_browser_sbom(self.root, REVISION)
        components = inventory["components"]
        self.assertEqual([component["name"] for component in components], sorted(scripts))
        self.assertEqual(len({component["bom-ref"] for component in components}), len(scripts))
        for component in components:
            self.assertEqual(component["type"], "file")
            self.assertNotIn("version", component)
            self.assertEqual(
                component["hashes"], [{"alg": "SHA-256", "content": hashlib.sha256(scripts[component["name"]]).hexdigest()}],
            )
            self.assertEqual(component["properties"], [{"name": "simpleoffice4me:source:revision", "value": REVISION}])
            url = component["externalReferences"][0]["url"]
            self.assertIn(f"/blob/{REVISION}/", url)
            self.assertNotIn(" ", url)
        same = build_browser_sbom(self.root, REVISION)
        self.assertEqual(inventory["serialNumber"], same["serialNumber"])
        self.put("static/js/app.js", b"changed();\n")
        changed = build_browser_sbom(self.root, REVISION)
        self.assertNotEqual(inventory["serialNumber"], changed["serialNumber"])
        self.assertNotEqual(components[0]["hashes"], changed["components"][0]["hashes"])

    def test_json_and_xml_keep_vendor_versions_optional_and_preserve_provenance(self):
        paths = {
            "static/bootstrap-5.0.1-dist/js/bootstrap.min.js": "5.0.1",
            "static/fontawesome-free-5.15.3-web/js/all.js": "5.15.3",
            "static/vendor/bootstrap-5.3.8/js/bootstrap.bundle.min.js": "5.3.8",
            "static/vendor/jsqr/jsQR.js": None,
        }
        for path in paths:
            self.put(path, b"/* synthetic fixture */")
        inventory = build_browser_sbom(self.root, REVISION)
        output = self.root / "browser.cdx.xml"
        write_xml_sbom(inventory, output)
        xml = ElementTree.parse(output).getroot()
        self.assertEqual(xml.attrib["serialNumber"], inventory["serialNumber"])
        self.assertEqual(
            xml.findtext("cdx:metadata/cdx:component/cdx:version", namespaces=CYCLONEDX), REVISION,
        )
        nodes = xml.findall("cdx:components/cdx:component", CYCLONEDX)
        self.assertEqual(len(nodes), len(paths))
        for component, node in zip(inventory["components"], nodes, strict=True):
            self.assertEqual(node.attrib["bom-ref"], component["bom-ref"])
            self.assertEqual(component.get("version"), paths[component["name"]])
            self.assertEqual(node.findtext("cdx:version", namespaces=CYCLONEDX), component.get("version"))
            self.assertEqual(node.findtext("cdx:name", namespaces=CYCLONEDX), component["name"])
            self.assertEqual(node.findtext("cdx:hashes/cdx:hash", namespaces=CYCLONEDX), component["hashes"][0]["content"])
            self.assertEqual(
                [item.text for item in node.findall("cdx:externalReferences/cdx:reference/cdx:url", CYCLONEDX)],
                [item["url"] for item in component["externalReferences"]],
            )
            self.assertEqual(
                {item.attrib["name"]: item.text for item in node.findall("cdx:properties/cdx:property", CYCLONEDX)},
                {item["name"]: item["value"] for item in component["properties"]},
            )

    def test_fails_closed_for_wrong_revision_missing_assets_or_symlink(self):
        with self.assertRaisesRegex(ValueError, "full Git"):
            build_browser_sbom(self.root, "main")
        with self.assertRaisesRegex(ValueError, "real static directory"):
            build_browser_sbom(self.root, REVISION)
        self.put("static/readme.txt", b"empty fixture")
        with self.assertRaisesRegex(ValueError, "no JavaScript assets"):
            build_browser_sbom(self.root, REVISION)
        outside = self.put("external/test.js", b"do not follow this")
        (self.root / "static" / "external").symlink_to(outside.parent, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            build_browser_sbom(self.root, REVISION)

    def test_release_and_preview_attach_separate_python_and_browser_inventories(self):
        stable = (WORKFLOWS / "project-release.yml").read_text(encoding="utf-8")
        preview = (WORKFLOWS / "project-preview-release.yml").read_text(encoding="utf-8")
        for workflow in (stable, preview):
            self.assertIn("python tools/generate_sbom.py --xml-output artifacts/sbom.cdx.xml", workflow)
            self.assertIn("tools/generate_sbom.py --browser-revision", workflow)
            self.assertIn("--output artifacts/browser-js-sbom.cdx.json --xml-output artifacts/browser-js-sbom.cdx.xml", workflow)
        for extension in ("json", "xml"):
            self.assertIn(f"cp artifacts/browser-js-sbom.cdx.{extension} release-downloads/", stable)
            self.assertIn(f"-browser-js-sbom.cdx.{extension}", stable)
        self.assertIn('"$validator" validate --input-file "artifacts/browser-js-sbom.cdx.$kind"', preview)
        self.assertIn('"release-files/SimpleOffice4Me-Preview-browser-js-sbom.cdx.$kind"', preview)
