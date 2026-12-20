"""The shared optional packer notice links back to the same comparison."""
from pathlib import Path
from types import SimpleNamespace
import unittest

from jinja2 import Environment, FileSystemLoader, select_autoescape


class PhaseGridPackerRecheckTest(unittest.TestCase):
    def test_recheck_keeps_the_requested_comparison(self):
        templates = Path(__file__).resolve().parents[1] / "templates"
        env = Environment(loader=FileSystemLoader(templates), autoescape=select_autoescape())
        notice = env.get_template("documents/_phasegrid_packer_setup.html")
        unified = "documents.phase_archive_compare"
        legacy = "documents.phasegrid_compare"

        for endpoint, expected in ((unified, unified), (legacy, legacy), ("other", legacy)):
            with self.subTest(endpoint=endpoint):
                calls = []

                def url_for(target, **values):
                    calls.append((target, values))
                    return "/" + target

                html = notice.render(
                    request=SimpleNamespace(endpoint=endpoint),
                    g=SimpleNamespace(language="en"),
                    document_id="synthetic-document",
                    packer_setup={"target": "android", "missing": [("7-Zip",)]},
                    url_for=url_for,
                )
                self.assertIn(f'href="/{expected}"', html)
                self.assertEqual([(expected, {"document_id": "synthetic-document"})], calls)
                self.assertIn("Check availability again", html)
                self.assertNotIn("<form", html)


if __name__ == "__main__":
    unittest.main()
