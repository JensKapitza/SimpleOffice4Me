"""The unified standalone PhaseGrid decoder follows the download language."""
from bs4 import BeautifulSoup
from tests.http_api_fixture import PublicHttpTestCase


class PhaseArchiveLanguageTests(PublicHttpTestCase):
    def test_unified_decoder_keeps_language_without_remote_assets(self):
        for language, title, pick in (
            ("de", "PhaseGrid-Archiv offline öffnen", "Archiv auswählen"),
            ("en", "Open a PhaseGrid archive offline", "Choose archive"),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.client.get("/documents/phasegrid/download/unified-offline.html")
                self.assertEqual(response.status_code, 200)
                page = BeautifulSoup(response.data, "html.parser")
                self.assertEqual(page.html["lang"], language)
                self.assertEqual(page.h1.get_text(), title)
                self.assertEqual(page.select_one('label[for="canvas-input"]').get_text(), pick)
                cancel = page.select_one("button#canvas-cancel")
                self.assertEqual("button", cancel["type"])
                self.assertTrue(cancel.has_attr("hidden"))
                self.assertEqual("Prüfung abbrechen" if language == "de" else "Cancel verification", cancel.get_text())
                self.assertIsNone(page.select_one("script[src], link[href]"))
                self.assertIn("no-store", response.headers["Cache-Control"])
