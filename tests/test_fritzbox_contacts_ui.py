from __future__ import annotations

import re
import unittest
from pathlib import Path

from flask import Flask, g, render_template_string


class FritzBoxContactsUiTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.template = Path("templates/documents/fritzbox_contacts.html").read_text(encoding="utf-8")

    def _render_alert(self, opening_tag: str, language: str) -> str:
        match = re.search(re.escape(opening_tag) + r"(?P<body>.*?)\n\s*</div>", self.template, re.S)
        self.assertIsNotNone(match)
        with self.app.test_request_context("/"):
            g.language = language
            return render_template_string(match.group("body"))

    def test_requirements_render_as_emphasis_in_both_languages(self):
        for language, phrase in (
            ("de", "Zugriff für Anwendungen im Heimnetz"),
            ("en", "access for applications in the home network"),
        ):
            with self.subTest(language=language):
                rendered = self._render_alert('<div class="alert alert-secondary">', language)
                self.assertIn(f"<strong>{phrase}</strong>", rendered)
                self.assertNotIn("&lt;strong&gt;", rendered)

    def test_multiple_nat_guidance_keeps_vpn_and_tls_requirements(self):
        for language, expected in (
            ("de", ("private Route oder ein VPN", "Zertifikat zum Hostnamen", "durchdringt NAT nicht automatisch")),
            ("en", ("private route or VPN", "trusted certificate", "cannot traverse NAT automatically")),
        ):
            with self.subTest(language=language):
                rendered = self._render_alert('<div class="alert alert-light border py-2 mb-0">', language)
                for phrase in expected:
                    self.assertIn(phrase, rendered)


if __name__ == "__main__":
    unittest.main()
