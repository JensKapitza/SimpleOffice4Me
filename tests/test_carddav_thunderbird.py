import base64
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from app import app
from app.contact_store import ContactStore


class ThunderbirdCardDavCompatibilityTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.previous_root = app.config["DOCUMENT_ROOT"]
        app.config.update(TESTING=True, DOCUMENT_ROOT=str(Path(self.temp.name) / "documents"))
        self.store = ContactStore(app.config["DOCUMENT_ROOT"])
        self.store.activate_carddav("admin", "sicheres-app-passwort", "admin")
        self.store.upsert({"display_name": "Amy Beispiel"}, "admin", "amy")
        self.store.upsert({"display_name": "Ruby Beispiel"}, "admin", "ruby")
        self.client = app.test_client()
        token = base64.b64encode(b"admin:sicheres-app-passwort").decode("ascii")
        self.auth = {"Authorization": f"Basic {token}"}

    def tearDown(self):
        app.config["DOCUMENT_ROOT"] = self.previous_root
        self.temp.cleanup()

    def test_depth_one_propfind_enumerates_contact_resources(self):
        response = self.client.open(
            "/carddav/addressbooks/admin/default/",
            method="PROPFIND",
            headers={**self.auth, "Depth": "1"},
        )
        body = response.get_data(as_text=True)
        self.assertEqual(207, response.status_code)
        self.assertIn("/carddav/addressbooks/admin/default/amy.vcf", body)
        self.assertIn("/carddav/addressbooks/admin/default/ruby.vcf", body)
        self.assertIn("getetag", body)

    def test_collection_advertises_reports_and_actual_vcard_output_version(self):
        response = self.client.open(
            "/carddav/addressbooks/admin/default/",
            method="PROPFIND",
            headers=self.auth,
        )
        body = response.get_data(as_text=True)
        self.assertIn("supported-report-set", body)
        self.assertIn("addressbook-query", body)
        self.assertIn("addressbook-multiget", body)
        self.assertNotIn('version="3.0"', body)
        self.assertIn('version="4.0"', body)
        self.assertIn("getctag", body)

    def _birthday_fixture(self):
        names = {
            "yearless": ("Synthetic yearless contact", "--02-29", "BDAY:--0229"),
            "known": ("Synthetic known-year contact", "1996-04-15", "BDAY:19960415"),
            "missing": ("Synthetic undated contact", "", ""),
        }
        collection = "/carddav/addressbooks/admin/default/"
        for key, (name, birthday, _) in names.items():
            self.store.upsert({"display_name": name, "birthday": birthday}, "admin", key)
        return collection, names

    def test_vcard4_get_and_multiget_keep_unknown_year_and_match_wire_etags(self):
        collection, names = self._birthday_fixture()
        raw_before = self.store.contacts_path.read_bytes()
        ns = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:carddav"}
        hrefs = "".join(f"<d:href>{collection}{key}.vcf</d:href>" for key in names)
        report = self.client.open(
            collection, method="REPORT",
            data=(f'<c:addressbook-multiget xmlns:d="DAV:" xmlns:c="{ns["c"]}">'
                  f'<d:prop><d:getetag/><c:address-data/></d:prop>{hrefs}</c:addressbook-multiget>'),
            headers={**self.auth, "Content-Type": "application/xml"},
        )
        self.assertEqual(207, report.status_code)
        by_href = {row.findtext("d:href", namespaces=ns): row for row in ElementTree.fromstring(report.data)}
        for key, (_, internal, expected) in names.items():
            with self.subTest(key=key):
                href = collection + key + ".vcf"
                card = self.client.get(href, headers=self.auth)
                self.assertEqual(200, card.status_code)
                raw = card.get_data(as_text=True)
                lines = [line for line in raw.splitlines() if line.startswith("BDAY")]
                self.assertEqual(lines, [expected] if expected else [])
                self.assertIn("VERSION:4.0", raw)
                entry = by_href[href]
                self.assertEqual(entry.findtext(".//d:getetag", namespaces=ns), card.headers["ETag"])
                self.assertEqual(entry.findtext(".//c:address-data", namespaces=ns).splitlines(), raw.splitlines())
                self.assertEqual(internal, self.store.get(key, "admin")["fields"].get("birthday", ""))
        self.assertEqual(raw_before, self.store.contacts_path.read_bytes())

    def test_editing_unrelated_vcard_property_keeps_yearless_birthday_and_rejects_stale_etag(self):
        collection, _ = self._birthday_fixture()
        href = collection + "yearless.vcf"
        card = self.client.get(href, headers=self.auth)
        etag = card.headers["ETag"]
        wire = card.get_data(as_text=True)
        self.assertIn("BDAY:--0229", wire)
        updated = wire.replace("END:VCARD", "NOTE:Synthetic change\r\nEND:VCARD")
        headers = {**self.auth, "If-Match": etag, "Content-Type": "text/vcard"}
        written = self.client.put(href, data=updated, headers=headers)
        self.assertIn(written.status_code, (200, 201, 204))
        self.assertEqual(self.client.put(href, data=wire, headers=headers).status_code, 412)
        result = self.client.get(href, headers=self.auth)
        self.assertIn("BDAY:--0229", result.get_data(as_text=True))
        self.assertIn("NOTE:Synthetic change", result.get_data(as_text=True))
        self.assertNotEqual(etag, result.headers["ETag"])
        self.assertEqual("--02-29", self.store.get("yearless", "admin")["fields"]["birthday"])
        self.assertEqual("1996-04-15", self.store.get("known", "admin")["fields"]["birthday"])

    def test_selected_vcard_does_not_restore_hidden_birthday_or_guess_legacy_text(self):
        self._birthday_fixture()
        self.assertNotIn("BDAY", self.store.vcard("yearless", "admin", selected_fields={"display_name"}))
        self.store.upsert({"display_name": "Legacy fixture", "birthday": "unknown"}, "admin", "legacy")
        self.assertIn("BDAY:unknown", self.store.vcard("legacy", "admin"))
        self.assertEqual("unknown", self.store.get("legacy", "admin")["fields"]["birthday"])

    def test_multiget_returns_only_requested_contact(self):
        body = """<?xml version='1.0' encoding='utf-8'?>
        <card:addressbook-multiget xmlns:d='DAV:' xmlns:card='urn:ietf:params:xml:ns:carddav'>
          <d:prop><d:getetag/><card:address-data/></d:prop>
          <d:href>/carddav/addressbooks/admin/default/amy.vcf</d:href>
        </card:addressbook-multiget>"""
        response = self.client.open(
            "/carddav/addressbooks/admin/default/",
            method="REPORT",
            data=body,
            headers={**self.auth, "Content-Type": "application/xml"},
        )
        text = response.get_data(as_text=True)
        self.assertEqual(207, response.status_code)
        self.assertIn("amy.vcf", text)
        self.assertIn("Amy Beispiel", text)
        self.assertNotIn("ruby.vcf", text)
        self.assertNotIn("Ruby Beispiel", text)


if __name__ == "__main__":
    unittest.main()
