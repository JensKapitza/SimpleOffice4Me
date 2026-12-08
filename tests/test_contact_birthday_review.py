"""Inspect the private birthday review flow using ordinary authenticated HTTP."""
from bs4 import BeautifulSoup

from app import app
from app.contact_store import ContactStore
from tests.http_api_fixture import PublicHttpTestCase


class ContactBirthdayReviewTests(PublicHttpTestCase):
    path = "/documents/contacts/birthdays"

    def setUp(self):
        super().setUp()
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"

    def _page(self, url):
        response = self.client.get(url)
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        return BeautifulSoup(response.data, "html.parser")

    def test_review_shows_both_sources_and_clears_after_explicit_correction(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        mail = "same@example.test"
        store.upsert({"display_name": "Synthetic first", "email": mail, "birthday": "--05-01"},
                     "owner", "first", {"provider": "Fixture source one"})
        store.upsert({"display_name": "Synthetic second", "email": mail, "birthday": "2000-05-02"},
                     "owner", "second", {"provider": "Fixture source two"})
        store.upsert({"display_name": "Private third", "email": mail, "birthday": "--05-03"},
                     "other", "private", {"provider": "Private source"})
        store.upsert({"display_name": "No conflict", "birthday": "--05-04"}, "owner", "plain")

        page = self._page(self.path + "?view=review")
        self.assertEqual("Zu prüfen (2)", page.select_one('nav[aria-label="Geburtstage filtern"] [aria-current="page"]').get_text(strip=True))
        rows = page.select("main tbody tr")
        self.assertEqual(2, len(rows))
        first = rows[0].get_text(" ", strip=True)
        for value in ("--05-01", "Jahr unbekannt", "2000-05-02", "Fixture source one",
                      "Fixture source two", "Geburtstag prüfen"):
            self.assertIn(value, first)
        self.assertNotIn("Private source", page.get_text())
        self.assertNotIn("No conflict", page.get_text())
        self.assertIn("No conflict", self._page(self.path).get_text())

        detail = self.client.get("/documents/contacts/first")
        section = BeautifulSoup(detail.data, "html.parser").select_one('section[aria-labelledby="birthday-review"]')
        self.assertIn("Fixture source one", section.get_text())
        self.assertIn("Fixture source two", section.get_text())
        self.assertNotIn("Private source", section.get_text())

        # Choose a correction explicitly. A dated row and yearless row on the
        # same day are compatible; no merge, inferred year or other write.
        update = self.client.post("/documents/contacts", headers=self._csrf_headers(self.client),
                                  data={"contact_id": "second", "display_name": "Synthetic second",
                                        "email": mail, "birthday": "2000-05-01"})
        self.assertEqual(302, update.status_code)
        self.assertTrue(update.headers["Location"].endswith("/documents/contacts/second"))
        self.assertEqual("Fixture source two", store.get("second", "owner")["source"]["provider"])
        page = self._page(self.path + "?view=review")
        self.assertIn("Keine widersprüchlichen Geburtstage gefunden.", page.get_text())
        self.assertEqual("--05-01", store.get("first", "owner")["fields"]["birthday"])

    def test_legacy_compact_dates_render_and_can_be_edited_without_guessing_a_year(self):
        from app.android_managed_snapshot import contact_rows

        store = ContactStore(app.config["DOCUMENT_ROOT"])
        store.upsert({"display_name": "Legacy leap", "birthday": "--0229"}, "owner", "legacy")
        store.upsert({"display_name": "Compact August", "birthday": "19960802"}, "owner", "august")
        store.upsert({"display_name": "Invalid non-leap", "birthday": "19990229"}, "owner", "invalid")
        before = store.contacts_path.read_bytes()
        rows = self._page(self.path).select("main tbody tr")
        self.assertEqual(["--02-29", "1996-08-02"], [row.select("td")[1].get_text(" ", strip=True).split()[0] for row in rows])
        detail_url = "/documents/contacts/legacy"
        detail = BeautifulSoup(self.client.get(detail_url).data, "html.parser")
        field = detail.select_one("#contact-birthday")
        self.assertEqual("--02-29", field["value"])
        projected = {row["id"]: row["birthday"] for row in contact_rows(app.config["DOCUMENT_ROOT"], "owner")}
        self.assertEqual({"legacy": "--02-29", "august": "1996-08-02", "invalid": ""}, projected)
        self.assertEqual(before, store.contacts_path.read_bytes())
        reply = self.client.post("/documents/contacts", headers=self._csrf_headers(self.client, detail_url), data={
            "contact_id": "legacy", "display_name": "Edited name", "birthday": field["value"],
        })
        self.assertEqual((302, detail_url), (reply.status_code, reply.location))
        fields = store.get("legacy", "owner")["fields"]
        self.assertEqual(("Edited name", "--02-29"), (fields["display_name"], fields["birthday"]))
        self.assertEqual("19990229", store.get("invalid", "owner")["fields"]["birthday"])

    def test_shared_imported_secondary_email_warns_without_touching_contacts(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        shared = "secondary@example.test"
        for ident, primary, birth, owner in (
            ("one", "one@example.test", "--05-12", "owner"),
            ("two", "two@example.test", "1986-05-21", "owner"),
            ("invisible", "three@example.test", "1986-05-22", "another-user"),
        ):
            value = shared.upper() if ident == "two" else shared
            store.upsert({"display_name": ident, "email": primary, "birthday": birth,
                          "custom_vcard_000_email": f'item1.EMAIL;X-LABEL="source:{ident}";TYPE=WORK:{value}'},
                         owner, ident, {"provider": f"source-{ident}"})
        store.upsert({"display_name": "Same name", "birthday": "--02-01"}, "owner", "unmatched-1")
        store.upsert({"display_name": "Same name", "birthday": "--02-02"}, "owner", "unmatched-2")
        before = store.contacts("owner")
        page = self._page(self.path + "?view=review")
        rows = page.select("main tbody tr")
        self.assertEqual(2, len(rows))
        for row in rows:
            text = row.get_text(" ", strip=True)
            for value in ("--05-12", "1986-05-21", "source-one", "source-two", "Geburtstag prüfen"):
                self.assertIn(value, text)
        self.assertNotIn("source-invisible", page.get_text())
        self.assertNotIn(shared, page.get_text())
        self.assertEqual(before, store.contacts("owner"))

        for ident, birth in (("matching-yearless", "--12-03"), ("matching-dated", "1990-12-03")):
            store.upsert({"display_name": ident, "birthday": birth,
                          "custom_vcard_000_email": "EMAIL:compatible@example.test"}, "owner", ident)
        page = self._page(self.path + "?view=review")
        self.assertEqual(2, len(page.select("main tbody tr")))
        self.assertNotIn("matching-yearless", page.get_text())

    def test_imported_primary_email_and_phone_allow_quoted_parameter_colons(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        shared = "synthetic-address@example.test"
        for ident, label, birth, phone in (
            ("primary-first", "home:label", "--03-10", "tel:+49123456789"),
            ("primary-second", "work:label", "1993-03-11", "tel:+49123456780"),
        ):
            card = "\r\n".join(("BEGIN:VCARD", "VERSION:4.0", "FN:Synthetic " + ident,
                                f'EMAIL;X-LABEL="{label}":{shared}',
                                f'TEL;X-LABEL="{label}":{phone}',
                                "BDAY:" + birth, "END:VCARD", ""))
            contact = store.upsert_vcard(card, "owner", ident)
            self.assertEqual(shared, contact["fields"]["email"])
            self.assertEqual(phone, contact["fields"]["phone"])
        before = store.contacts("owner")
        page = self._page(self.path + "?view=review")
        self.assertEqual(2, len(page.select("main tbody tr")))
        self.assertNotIn(shared, page.get_text())
        self.assertEqual(before, store.contacts("owner"))

    def test_review_filter_stays_selected_when_paginating(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        for i in range(51):
            store.upsert({"display_name": f"Fixture {i:02}", "email": "group@example.test",
                          "birthday": f"--05-{1 + (i % 2):02}"}, "owner", f"contact-{i:02}")
        store.upsert({"display_name": "Outside review", "birthday": "--05-04"}, "owner", "plain")
        first = self._page(self.path + "?view=review")
        self.assertEqual(50, len(first.select("main tbody tr")))
        next_link = first.select_one('a[rel="next"]')["href"]
        self.assertIn("view=review", next_link)
        last = self._page(next_link)
        self.assertEqual(1, len(last.select("main tbody tr")))
        self.assertIn("view=review", last.select_one('a[rel="prev"]')["href"])
        self.assertNotIn("Outside review", last.get_text())

    def test_english_review_and_html_escaped_source(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        source = "<img src=x onerror=alert(1)>"
        store.upsert({"display_name": "Same contact", "email": "same@example.test", "birthday": "1990-05-01"},
                     "owner", "owner-one", {"provider": source})
        store.upsert({"display_name": "Same contact", "email": "same@example.test", "birthday": "1991-05-01"},
                     "owner", "owner-two", {"provider": "Contact source two"})
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "en"
        response = self._page(self.path + "?view=review")
        html = str(response)
        self.assertIn("Needs review (2)", html)
        self.assertIn("Contact source:", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)
        self.assertNotIn("<img src=x onerror=alert(1)>", html)
        detail = self.client.get("/documents/contacts/owner-one")
        self.assertIn(b"Check birthday", detail.data)
        self.assertIn(b"Contact source:", detail.data)

    def test_private_and_same_name_without_shared_identifier_do_not_warn(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        store.upsert({"display_name": "Repeated name", "email": "one@example.test", "birthday": "1990-05-01"},
                     "owner", "one", {"provider": "Owner source"})
        store.upsert({"display_name": "Repeated name", "email": "two@example.test", "birthday": "1991-05-01"},
                     "owner", "two", {"provider": "Other owner source"})
        store.upsert({"display_name": "Private", "email": "one@example.test", "birthday": "1980-05-01"},
                     "other", "private", {"provider": "Private source"})
        review = self._page(self.path + "?view=review")
        self.assertIn("Keine widersprüchlichen Geburtstage gefunden.", review.get_text())
        self.assertNotIn("Repeated name", review.get_text())
        all_birthdays = self._page(self.path)
        self.assertIn("Owner source", all_birthdays.get_text())
        self.assertIn("Other owner source", all_birthdays.get_text())
        self.assertNotIn("Private source", all_birthdays.get_text())
