"""Read-only original calendar context in an existing invoice selection."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app, db
from app.calendar_collections import CalendarCollections
from app.calendar_store import CalendarStore
from app.contact_store import ContactStore
from tests.http_api_fixture import PublicHttpTestCase


class InvoiceAppointmentOriginalHttpTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        from app.password_security import hash_password
        with app.app_context():
            connection = db.get_db()
            connection.execute("INSERT INTO user(username,password,is_admin,created_at,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                               ("reader", hash_password("test-only-api-password")))
            connection.commit()
            self.reader_id = connection.execute("SELECT id FROM user WHERE username='reader'").fetchone()[0]
        self.reader = app.test_client()
        self._login(self.reader, "reader")
        self.root = Path(app.config["DOCUMENT_ROOT"])
        self.contacts = ContactStore(self.root)
        self.calendar = CalendarStore(self.root)
        self.collections = CalendarCollections(self.root)
        self.contact = self.contacts.upsert({"display_name": "Same name"}, "owner")
        self.other_contact = self.contacts.upsert({"display_name": "Same name"}, "reader")
        self.event = self.calendar.add("Synthetic original", "Internal <note>\nline two",
                                       "2026-03-01T10:00", "2026-03-01T11:00",
                                       self.contact["contact_id"], "owner",
                                       metadata={"location": "Synthetic site", "billable": "1",
                                                 "billing_description": "Invoice-only description",
                                                 "billing_quantity": "2", "billing_net_price": "75"})
        self.other = self.calendar.add("Other contact", "Other private note",
                                       "2026-03-01T10:00", "2026-03-01T11:00",
                                       self.other_contact["contact_id"], "reader", metadata={"billable": "1"})
        self.path = f"/documents/business/contacts/{self.contact['contact_id']}/appointment-invoice-candidates.json"

    def test_owner_original_separate_from_billing_current_fields_and_no_mutation(self):
        before = self.calendar.path.read_bytes()
        response = self.client.get(self.path)
        self.assertEqual(200, response.status_code)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
        item, = response.get_json()["items"]
        self.assertEqual(self.event["event_id"], item["source_id"])
        self.assertEqual("Invoice-only description", item["description"])
        self.assertEqual(("2", "75"), (item["quantity"], item["net_price"]))
        self.assertEqual({"title": "Synthetic original", "description": "Internal <note>\nline two",
                          "location": "Synthetic site", "start": self.event["start"], "end": self.event["end"]},
                         item["original"])
        self.assertNotIn(self.other["event_id"], response.get_data(as_text=True))
        self.assertEqual(before, self.calendar.path.read_bytes())
        self.assertFalse((self.root / ".simpleoffice-meta/invoices").exists())
        for language, label in (("de", "Gespeicherter Originaltermin"), ("en", "Stored original appointment")):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            editor = self.client.get(f"/documents/business/contacts/{self.contact['contact_id']}/invoice")
            self.assertEqual(200, editor.status_code)
            self.assertIn(label, editor.get_data(as_text=True))
            self.assertIn("js/invoice_appointment_original.js", editor.get_data(as_text=True))
            self.assertNotIn("Internal &lt;note&gt;", editor.get_data(as_text=True))
            from bs4 import BeautifulSoup
            dom = BeautifulSoup(editor.data, "html.parser")
            panel = dom.select_one("#appointment-results-panel")
            trigger = dom.select_one("#load-appointment-lines")
            self.assertTrue(panel.has_attr("hidden"))
            self.assertEqual("appointment-results-panel", trigger["aria-controls"])
            self.assertEqual("false", trigger["aria-expanded"])
            self.assertEqual("button", trigger["type"])
            status = panel.select_one("#appointment-results-status")
            self.assertEqual(("status", "polite", "true"),
                             (status["role"], status["aria-live"], status["aria-atomic"]))
            self.assertEqual("false", panel.select_one("#appointment-results")["aria-busy"])
            self.assertFalse(panel.select("input, textarea, select, [name]"))
            import json
            script = next(script.get_text() for script in dom.select("script")
                          if "InvoiceAppointmentOriginal.bindPicker(" in script.get_text())
            labels, _ = json.JSONDecoder().raw_decode(script.split(",originalLabels,labels:", 1)[1])
            expected = (("Termine werden geladen", "Terminzugriff nicht verfügbar",
                         "Termine wurden geändert", "Keine abrechenbaren Termine vorhanden",
                         "Alle verfügbaren Termine stehen bereits") if language == "de" else
                        ("Loading appointments", "Appointment access is unavailable",
                         "Appointments changed", "No unbilled appointments",
                         "All available appointments are already"))
            for key, prefix in zip(("loading", "denied", "changed", "none", "allSelected"), expected):
                self.assertTrue(labels[key].startswith(prefix))
            self.assertEqual("Originalangaben zum Termin sind nicht verfügbar." if language == "de"
                             else "Original appointment details are unavailable.", labels["originalUnavailable"])

        self.calendar.set_lifecycle_status(self.event["event_id"], "cancelled", "owner")
        self.assertEqual([], self.client.get(self.path).get_json()["items"])

    def test_same_name_contact_and_default_collection_owner_acl(self):
        self.assertEqual(403, self.reader.get(self.path).status_code)
        self.contacts.share(self.contact["contact_id"], ["reader"], "owner")
        self.calendar.share(self.event["event_id"], {"reader": "read"}, "owner")
        # A reader's own default collection does not authorize another owner's.
        item, = self.reader.get(self.path).get_json()["items"]
        self.assertNotIn("original", item)
        self.assertEqual("Invoice-only description", item["description"])
        self.collections.update_sharing("default", {"reader": "read"}, "owner")
        item, = self.reader.get(self.path).get_json()["items"]
        self.assertEqual("Synthetic site", item["original"]["location"])
        self.assertNotIn(self.other["event_id"], self.reader.get(self.path).get_data(as_text=True))
        with app.app_context():
            connection = db.get_db()
            connection.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP)", (self.reader_id, "calendar"))
            connection.commit()
        item, = self.reader.get(self.path).get_json()["items"]
        self.assertNotIn("original", item)
        self.assertNotIn("Internal", self.reader.get(self.path).get_data(as_text=True))

    def test_collection_or_session_revoked_after_json_discards_original(self):
        from app.invoice_appointment_original import jsonify
        self.contacts.share(self.contact["contact_id"], ["reader"], "owner")
        self.calendar.share(self.event["event_id"], {"reader": "read"}, "owner")
        self.collections.update_sharing("default", {"reader": "read"}, "owner")

        def revoke_collection(*args, **kwargs):
            result = jsonify(*args, **kwargs)
            self.collections.update_sharing("default", {}, "owner")
            return result
        with patch("app.invoice_appointment_original.jsonify", side_effect=revoke_collection):
            response = self.reader.get(self.path)
        self.assertEqual(409, response.status_code)
        self.assertNotIn("Internal", response.get_data(as_text=True))
        self.assertNotIn("Synthetic site", response.get_data(as_text=True))
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.collections.update_sharing("default", {"reader": "read"}, "owner")

        def revoke_session(*args, **kwargs):
            result = jsonify(*args, **kwargs)
            with app.app_context():
                connection = db.get_db()
                connection.execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (self.reader_id,))
                connection.commit()
            return result
        with patch("app.invoice_appointment_original.jsonify", side_effect=revoke_session):
            response = self.reader.get(self.path)
        self.assertEqual(403, response.status_code)
        self.assertNotIn("Internal", response.get_data(as_text=True))

    def test_final_candidate_read_rechecks_session_contact_calendar_and_billing(self):
        from app import invoice_appointment_original as selection

        self.contacts.share(self.contact["contact_id"], ["reader"], "owner")
        self.calendar.share(self.event["event_id"], {"reader": "read"}, "owner")
        self.collections.update_sharing("default", {"reader": "read"}, "owner")
        before = self.calendar.path.read_bytes()
        original_read = selection._candidate_items

        for mode in ("contact", "calendar", "session"):
            with self.subTest(mode=mode):
                calls = []
                def read_then_revoke(*args):
                    items = original_read(*args)
                    calls.append(True)
                    if len(calls) == 2:
                        if mode == "contact":
                            self.contacts.share(self.contact["contact_id"], [], "owner")
                        else:
                            connection = db.get_db()
                            if mode == "calendar":
                                connection.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP)", (self.reader_id, "calendar"))
                            else:
                                connection.execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (self.reader_id,))
                            connection.commit()
                    return items
                with patch.object(selection, "_candidate_items", side_effect=read_then_revoke):
                    response = self.reader.get(self.path)
                self.contacts.share(self.contact["contact_id"], ["reader"], "owner")
                with app.app_context():
                    db.get_db().execute("DELETE FROM user_permission WHERE user_id=? AND feature='calendar'", (self.reader_id,))
                    db.get_db().commit()
                self._login(self.reader, "reader")
                self.assertEqual(2, len(calls))
                self.assertEqual(403, response.status_code)
                self.assertNotIn("Internal", response.get_data(as_text=True))
                self.assertNotIn(self.event["event_id"], response.get_data(as_text=True))
                self.assertEqual("no-store", response.headers["Cache-Control"])

        # A newly issued booking must not be offered again from the old billed set.
        with patch("app.business_documents._billed_appointment_sources",
                   side_effect=[set(), {self.event["event_id"]}]) as billed:
            stale = self.reader.get(self.path)
        self.assertEqual(2, billed.call_count)
        self.assertEqual(409, stale.status_code)
        self.assertNotIn(self.event["event_id"], stale.get_data(as_text=True))
        self.assertEqual(before, self.calendar.path.read_bytes())

    def test_contact_revoked_during_final_authority_calendar_read(self):
        from app import invoice_appointment_original as selection

        self.contacts.share(self.contact["contact_id"], ["reader"], "owner")
        self.calendar.share(self.event["event_id"], {"reader": "read"}, "owner")
        self.collections.update_sharing("default", {"reader": "read"}, "owner")
        before = self.calendar.path.read_bytes()
        original = selection._calendar_feature
        reads = []

        def calendar_then_revoke():
            allowed = original()
            reads.append(allowed)
            if len(reads) == 5:
                self.contacts.share(self.contact["contact_id"], [], "owner")
            return allowed

        with patch.object(selection, "_calendar_feature", side_effect=calendar_then_revoke):
            response = self.reader.get(self.path)
        self.assertEqual([True] * 5, reads)
        self.assertFalse(self.contacts.can_manage(self.contact["contact_id"], "reader"))
        self.assertEqual(403, response.status_code)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        self.assertNotIn(self.event["event_id"], response.get_data(as_text=True))
        self.assertNotIn("Internal", response.get_data(as_text=True))
        self.assertEqual(before, self.calendar.path.read_bytes())

    def test_explicit_draft_rejects_new_appointment_after_reassignment_or_event_revocation(self):
        from app.business_documents import invoice
        from tests.test_einvoice_phase4 import SELLER, _form

        target = f"/documents/business/contacts/{self.contact['contact_id']}/invoice"
        directory = self.root / ".simpleoffice-meta/invoices"
        second = self.contacts.upsert({"display_name": "Another synthetic contact"}, "owner")
        form = _form()
        form["action"] = "save_draft"
        form.setlist("line_source_type", ["calendar_event"])
        form.setlist("line_source_id", [self.event["event_id"]])
        form.setlist("line_description", ["Explicitly edited billing line"])
        form.setlist("line_quantity", ["2"])
        form.setlist("line_net_price", ["75"])
        metadata = {"billable": "1", "billing_description": "Invoice-only description",
                    "billing_quantity": "2", "billing_net_price": "75", "location": "Synthetic site"}
        with patch("app.business_documents.business_settings", return_value=dict(SELLER)), \
             patch("app.business_documents._business_template_choices", return_value=[{"template_id": "test"}]), \
             patch("app.business_documents._business_template", return_value={"template_id": "test"}):
            selected, = self.client.get(self.path).json["items"]
            self.assertEqual(self.event["event_id"], selected["source_id"])
            self.calendar.update(self.event["event_id"], "Reassigned", "New note", "2026-03-02T10:00",
                                 "2026-03-02T11:00", second["contact_id"], "owner", "private", "", [], metadata=metadata)
            previous_calendar = self.calendar.path.read_bytes()
            before = set(directory.glob("*.json"))
            denied = self.client.post(target, data=form, headers=self._csrf_headers(self.client, target))
            self.assertEqual(200, denied.status_code)
            self.assertIn(b"a selected billable appointment no longer exists", denied.data)
            self.assertEqual(before, set(directory.glob("*.json")))
            self.assertEqual(previous_calendar, self.calendar.path.read_bytes())
            self.assertEqual([], self.client.get(self.path).json["items"])

            # Restore the original contact and expose it to a second actor,
            # then revoke only that actor's event permission after selection.
            self.calendar.update(self.event["event_id"], "Returned", "New note", "2026-03-03T10:00",
                                 "2026-03-03T11:00", self.contact["contact_id"], "owner", "private", "", [], metadata=metadata)
            self.contacts.share(self.contact["contact_id"], ["reader"], "owner")
            self.calendar.share(self.event["event_id"], {"reader": "read"}, "owner")
            selected, = self.reader.get(self.path).json["items"]
            self.assertEqual(self.event["event_id"], selected["source_id"])
            self.calendar.share(self.event["event_id"], {}, "owner")
            previous_calendar = self.calendar.path.read_bytes()
            denied = self.reader.post(target, data=form, headers=self._csrf_headers(self.reader, target))
            self.assertEqual(200, denied.status_code)
            self.assertIn(b"a selected billable appointment no longer exists", denied.data)
            self.assertEqual(before, set(directory.glob("*.json")))
            self.assertEqual(previous_calendar, self.calendar.path.read_bytes())
            self.assertEqual([], self.reader.get(self.path).json["items"])

            # The owner may intentionally save the current, edited billing
            # line as a draft; no final invoice or attached original is made.
            selected, = self.client.get(self.path).json["items"]
            self.assertIn("2026-03-03", selected["event_start"])
            saved = self.client.post(target, data=form, headers=self._csrf_headers(self.client, target))
            self.assertEqual(302, saved.status_code)
            row = invoice(self.root, saved.headers["Location"].rsplit("/", 1)[-1])
            self.assertEqual("draft", row["status"])
            self.assertFalse(row.get("document_id"))
            self.assertEqual(self.event["event_id"], row["lines"][0]["source_id"])
            self.assertEqual("Explicitly edited billing line", row["lines"][0]["description"])
            self.assertNotIn("original", row["lines"][0])
            self.assertEqual(previous_calendar, self.calendar.path.read_bytes())
            self.calendar.update(self.event["event_id"], "Reassigned again", "Later note", "2026-03-04T10:00",
                                 "2026-03-04T11:00", second["contact_id"], "owner", "private", "", [], metadata=metadata)
            # The existing draft can still remove a stale association and be
            # saved as an explicit manual billing line, not a new appointment.
            form["invoice_id"] = row["invoice_id"]
            form["draft_updated_at"] = row["updated_at"]
            form.setlist("line_source_type", [""])
            form.setlist("line_source_id", [""])
            cleaned = self.client.post(target, data=form, headers=self._csrf_headers(self.client, target))
            self.assertEqual(302, cleaned.status_code)
            self.assertEqual(row["invoice_id"], cleaned.headers["Location"].rsplit("/", 1)[-1])
            self.assertFalse(invoice(self.root, row["invoice_id"])["lines"][0].get("source_id"))

    def test_saved_editor_two_same_title_appointments_edit_and_reload_without_original_mutation(self):
        import json
        from bs4 import BeautifulSoup
        from app.business_documents import invoice
        from tests.test_einvoice_phase4 import SELLER, _form

        second = self.calendar.add(self.event["title"], "Second internal original", "2026-03-02T12:00",
            "2026-03-02T13:00", self.contact["contact_id"], "owner", metadata={"location": "Second synthetic site",
            "billable": "1", "billing_description": "Other billable text", "billing_quantity": "1", "billing_net_price": "20"})
        target = f"/documents/business/contacts/{self.contact['contact_id']}/invoice"
        ids = [self.event["event_id"], second["event_id"]]
        before = self.calendar.path.read_bytes()
        original = {item["source_id"]: item["original"] for item in self.client.get(self.path).json["items"]}
        self.assertEqual(self.event["title"], original[ids[0]]["title"])
        self.assertEqual(original[ids[0]]["title"], original[ids[1]]["title"])
        self.assertNotEqual(original[ids[0]], original[ids[1]])
        self.assertEqual("Second synthetic site", original[ids[1]]["location"])
        self.assertEqual("2026-03-02T12:00", original[ids[1]]["start"])
        self.assertEqual("2026-03-02T13:00", original[ids[1]]["end"])
        form = _form()
        form["action"] = "save_draft"
        for name, values in (("line_source_type", ["calendar_event"] * 2), ("line_source_id", ids),
                             ("line_description", ["Edited first", "Edited second"]), ("line_quantity", ["2", "1"]),
                             ("line_net_price", ["75", "20"]), ("line_vat_rate", ["19", "19"])):
            form.setlist(name, values)
        with patch("app.business_documents.business_settings", return_value=dict(SELLER)), \
             patch("app.business_documents._business_template_choices", return_value=[{"template_id": "test"}]), \
             patch("app.business_documents._business_template", return_value={"template_id": "test"}):
            saved = self.client.post(target, data=form, headers=self._csrf_headers(self.client, target))
            self.assertEqual(302, saved.status_code)
            invoice_id = saved.headers["Location"].rsplit("/", 1)[-1]
            editor = target + "?invoice_id=" + invoice_id
            for language, label in (("de", "Termin"), ("en", "Appointment")):
                with self.subTest(language=language):
                    with self.client.session_transaction() as state:
                        state["simpleoffice_language"] = language
                    response = self.client.get(editor)
                    self.assertEqual(200, response.status_code)
                    self.assertIn("no-store", response.headers["Cache-Control"])
                    dom = BeautifulSoup(response.data, "html.parser")
                    payload = dom.select_one("#invoice-draft-lines")
                    self.assertEqual({"id": "invoice-draft-lines", "type": "application/json"}, payload.attrs)
                    self.assertEqual(label, dom.select_one("#invoice-line-template")["data-appointment-label"])
                    lines = json.loads(payload.get_text())
                    self.assertEqual(ids, [line["source_id"] for line in lines])
                    self.assertEqual(["calendar_event"] * 2, [line["source_type"] for line in lines])
                    self.assertEqual(["Edited first", "Edited second"], [line["description"] for line in lines])
                    self.assertTrue(all("original" not in line for line in lines))
                    self.assertNotIn("Second internal original", response.get_data(as_text=True))
                    self.assertEqual(original, {item["source_id"]: item["original"] for item in self.client.get(self.path).json["items"]})
            form["invoice_id"] = invoice_id
            form["draft_updated_at"] = invoice(self.root, invoice_id)["updated_at"]
            form.setlist("line_source_type", [line["source_type"] for line in lines])
            form.setlist("line_source_id", [line["source_id"] for line in lines])
            form.setlist("line_description", ["Revised first", "Revised second"])
            form.setlist("line_quantity", ["3", "4"])
            updated = self.client.post(target, data=form, headers=self._csrf_headers(self.client, editor))
            self.assertEqual(302, updated.status_code)
            self.assertEqual(saved.headers["Location"], updated.headers["Location"])
            row = invoice(self.root, invoice_id)
            self.assertEqual("draft", row["status"])
            self.assertFalse(row.get("document_id"))
            self.assertEqual(ids, [line["source_id"] for line in row["lines"]])
            self.assertEqual(["Revised first", "Revised second"], [line["description"] for line in row["lines"]])
            self.assertEqual(["3", "4"], [line["quantity"] for line in row["lines"]])
            self.assertEqual(before, self.calendar.path.read_bytes())
            self.assertEqual(original, {item["source_id"]: item["original"] for item in self.client.get(self.path).json["items"]})
            self.calendar.set_lifecycle_status(ids[1], "cancelled", "owner")
            self.assertEqual({ids[0]: original[ids[0]]}, {item["source_id"]: item["original"] for item in self.client.get(self.path).json["items"]})
            reloaded = BeautifulSoup(self.client.get(editor).data, "html.parser")
            self.assertEqual(ids, [line["source_id"] for line in json.loads(reloaded.select_one("#invoice-draft-lines").get_text())])
            self.assertNotIn("Second internal original", reloaded.get_text())

    def test_finalization_rechecks_appointment_after_render_before_publication(self):
        from app.business_document_generation import _invoice_content_pdf, invoice
        from app.business_documents import contact_links
        from app.document_store import DocumentStore
        from tests.test_einvoice_phase4 import SELLER, _form

        target = f"/documents/business/contacts/{self.contact['contact_id']}/invoice"
        form = _form()
        form["action"] = "save_draft"
        form.setlist("line_source_type", ["calendar_event"])
        form.setlist("line_source_id", [self.event["event_id"]])
        other = self.contacts.upsert({"display_name": "Synthetic reassigned contact"}, "owner")
        metadata = {"billable": "1", "billing_description": "Invoice-only description",
                    "billing_quantity": "2", "billing_net_price": "75"}
        changed = []

        def render_during_reassignment(root, tpl, row):
            # Real user-equivalent source change during the rendering window.
            self.calendar.update(self.event["event_id"], "Now reassigned", "Synthetic note",
                                 "2026-03-02T10:00", "2026-03-02T11:00",
                                 other["contact_id"], "owner", "private", "", [], metadata=metadata)
            changed.append(self.calendar.path.read_bytes())
            return _invoice_content_pdf(row)

        with patch("app.business_documents.business_settings", return_value=dict(SELLER)), \
             patch("app.business_documents._business_template_choices", return_value=[{"template_id": "test"}]), \
             patch("app.business_documents._business_template", return_value={"template_id": "test"}), \
             patch("app.business_documents._v3_finance_enabled", return_value=False), \
             patch("app.business_documents._pdfa3_convert_detailed", side_effect=RuntimeError("optional synthetic converter unavailable")):
            saved = self.client.post(target, data=form, headers=self._csrf_headers(self.client, target))
            self.assertEqual(302, saved.status_code)
            draft_id = saved.headers["Location"].rsplit("/", 1)[-1]
            draft = invoice(self.root, draft_id)
            before_links = contact_links(self.root, self.contact["contact_id"])
            before_documents = DocumentStore(self.root).list_documents()
            form["invoice_id"] = draft_id
            form["draft_updated_at"] = draft["updated_at"]
            form["action"] = "finalize"
            with patch("app.business_documents._render_invoice_with_template", side_effect=render_during_reassignment):
                refused = self.client.post(target, data=form, headers=self._csrf_headers(self.client, target))
            self.assertEqual(1, len(changed))
            self.assertEqual(changed[0], self.calendar.path.read_bytes())
            row = invoice(self.root, draft_id)
            self.assertEqual("draft", row["status"])
            self.assertEqual(200, refused.status_code)
            self.assertFalse(row.get("document_id"))
            self.assertNotIn("issued", [item["type"] for item in row["history"]])
            self.assertEqual(before_links, contact_links(self.root, self.contact["contact_id"]))
            self.assertEqual(before_documents, DocumentStore(self.root).list_documents())

            # A deliberately restored source permits only the original draft to
            # be finalized, with the original selected identity and actual PDF.
            self.calendar.update(self.event["event_id"], "Restored", "Synthetic note",
                                 "2026-03-02T10:00", "2026-03-02T11:00",
                                 self.contact["contact_id"], "owner", "private", "", [], metadata=metadata)
            restored = self.calendar.path.read_bytes()
            form["draft_updated_at"] = row["updated_at"]
            from app import business_documents as operations
            from app.file_lock import exclusive_file_lock
            lock_path = self.calendar.path.parent / ".calendar-write.lock"
            observed = []
            store_pdf, write_json = operations._store_generated_pdf, operations.atomic_json_write

            def observe_store(*args, **kwargs):
                with exclusive_file_lock(lock_path, blocking=False) as acquired:
                    observed.append(("pdf", acquired))
                return store_pdf(*args, **kwargs)

            def observe_write(path, value):
                if path == operations._invoice_store_path(self.root, draft_id) and value.get("status") == "open":
                    with exclusive_file_lock(lock_path, blocking=False) as acquired:
                        observed.append(("open", acquired))
                return write_json(path, value)

            with patch("app.business_documents._render_invoice_with_template",
                       side_effect=lambda root, tpl, row: _invoice_content_pdf(row)), \
                 patch("app.business_documents._store_generated_pdf", side_effect=observe_store), \
                 patch("app.business_documents.atomic_json_write", side_effect=observe_write):
                accepted = self.client.post(target, data=form, headers=self._csrf_headers(self.client, target))
            self.assertEqual(302, accepted.status_code)
            self.assertEqual([("pdf", False), ("open", False), ("open", False)], observed)
            with exclusive_file_lock(lock_path, blocking=False) as acquired:
                self.assertTrue(acquired)  # released once publication completed
            row = invoice(self.root, draft_id)
            self.assertEqual("open", row["status"])
            self.assertEqual(self.event["event_id"], row["lines"][0]["source_id"])
            self.assertTrue(row["document_id"])
            self.assertEqual(1, len(contact_links(self.root, self.contact["contact_id"])))
            self.assertEqual([], self.client.get(self.path).json["items"])
            self.assertEqual(restored, self.calendar.path.read_bytes())

    def test_appointment_publication_rechecks_http_session_and_contact_after_render(self):
        from app import invoice_appointment_original as selection
        from app.business_document_generation import _invoice_content_pdf, invoice
        from app.business_documents import contact_links
        from app.document_store import DocumentStore
        from tests.test_einvoice_phase4 import SELLER, _form

        self.contacts.share(self.contact["contact_id"], ["reader"], "owner")
        self.calendar.share(self.event["event_id"], {"reader": "read"}, "owner")
        target = f"/documents/business/contacts/{self.contact['contact_id']}/invoice"
        for mode in ("contact", "session", "documents", "final_contact"):
            with self.subTest(mode=mode):
                event = self.calendar.add("Synthetic publication", "Private original",
                                          "2026-03-05T10:00", "2026-03-05T11:00",
                                          self.contact["contact_id"], "owner", metadata={"billable": "1"})
                self.calendar.share(event["event_id"], {"reader": "read"}, "owner")
                before_calendar = self.calendar.path.read_bytes()
                before_documents = DocumentStore(self.root).list_documents()
                before_links = contact_links(self.root, self.contact["contact_id"])
                form = _form()
                form["action"] = "save_draft"
                form.setlist("line_source_type", ["calendar_event"])
                form.setlist("line_source_id", [event["event_id"]])

                def render_then_revoke(root, tpl, row):
                    pdf = _invoice_content_pdf(row)
                    if mode == "contact":
                        self.contacts.share(self.contact["contact_id"], [], "owner")
                    elif mode != "final_contact":
                        connection = db.get_db()
                        if mode == "session":
                            connection.execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (self.reader_id,))
                        else:
                            connection.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP)", (self.reader_id, "documents"))
                        connection.commit()
                    return pdf

                original_calendar = selection._calendar_feature
                final_reads = []

                def calendar_then_revoke():
                    allowed = original_calendar()
                    final_reads.append(allowed)
                    if mode == "final_contact":
                        self.contacts.share(self.contact["contact_id"], [], "owner")
                    return allowed

                with patch("app.business_documents.business_settings", return_value=dict(SELLER)), \
                     patch("app.business_documents._business_template_choices", return_value=[{"template_id": "test"}]), \
                     patch("app.business_documents._business_template", return_value={"template_id": "test"}), \
                     patch("app.business_documents._v3_finance_enabled", return_value=False), \
                     patch("app.business_documents._pdfa3_convert_detailed", side_effect=RuntimeError("optional synthetic converter unavailable")):
                    saved = self.reader.post(target, data=form, headers=self._csrf_headers(self.reader, target))
                    self.assertEqual(302, saved.status_code)
                    draft_id = saved.headers["Location"].rsplit("/", 1)[-1]
                    draft = invoice(self.root, draft_id)
                    form["invoice_id"] = draft_id
                    form["draft_updated_at"] = draft["updated_at"]
                    form["action"] = "finalize"
                    headers = self._csrf_headers(self.reader, target)
                    with patch("app.business_documents._render_invoice_with_template", side_effect=render_then_revoke), \
                         patch.object(selection, "_calendar_feature", side_effect=calendar_then_revoke):
                        refused = self.reader.post(target, data=form, headers=headers)
                if mode == "final_contact":
                    self.assertEqual([True], final_reads)
                    self.assertFalse(self.contacts.can_manage(self.contact["contact_id"], "reader"))
                self.contacts.share(self.contact["contact_id"], ["reader"], "owner")
                with app.app_context():
                    db.get_db().execute("DELETE FROM user_permission WHERE user_id=? AND feature='documents'", (self.reader_id,))
                    db.get_db().commit()
                self._login(self.reader, "reader")

                row = invoice(self.root, draft_id)
                self.assertEqual(403, refused.status_code)
                self.assertNotIn("Same name", refused.get_data(as_text=True))
                self.assertEqual("draft", row["status"])
                self.assertFalse(row.get("document_id"))
                self.assertNotIn("issued", [item["type"] for item in row["history"]])
                self.assertEqual(before_links, contact_links(self.root, self.contact["contact_id"]))
                self.assertEqual(before_documents, DocumentStore(self.root).list_documents())
                self.assertEqual(before_calendar, self.calendar.path.read_bytes())

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_INVOICE_APPOINTMENT_BROWSER") == "1", "named Chromium invoice appointment gate")
    def test_mobile_desktop_original_context_keyboard_selection_and_reload(self):
        from threading import Thread
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        second = self.calendar.add("Second synthetic original", "Second internal note", "2026-02-24T10:00", "2026-02-24T11:00", self.contact["contact_id"], "owner",
                                   metadata={"billable": "1", "billing_description": "Second invoice line", "billing_net_price": "20"})
        before = self.calendar.path.read_bytes()
        original_editor = f"/documents/business/contacts/{self.contact['contact_id']}/invoice"

        def open_editor(browser, client, language, width, path=original_editor):
            with client.session_transaction() as state:
                state["simpleoffice_language"] = language
            cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
            cookie = client.get_cookie(cookie_name)
            context = browser.new_context(viewport={"width": width, "height": 850}, service_workers="block")
            context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
            page = context.new_page()
            page.goto(origin + path)
            return context, page

        def tab_to(page, locator):
            for _ in range(120):
                if locator.evaluate("el => document.activeElement === el"):
                    break
                page.keyboard.press("Tab")
            expect(locator).to_be_focused()

        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                with sync_playwright() as runtime, runtime.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None) as browser:
                    for width, language, summary, all_selected in ((390, "de", "Gespeicherter Originaltermin", "Alle verfügbaren Termine stehen bereits"),
                                                                   (1280, "en", "Stored original appointment", "All available appointments are already")):
                        with self.subTest(width=width, language=language):
                            context, page = open_editor(browser, self.client, language, width)
                            with context:
                                trigger = page.locator("#load-appointment-lines")
                                panel = page.locator("#appointment-results-panel")
                                target = panel.locator("#appointment-results")
                                status = panel.locator("#appointment-results-status")
                                expect(panel).not_to_be_visible()
                                expect(trigger).to_have_attribute("aria-expanded", "false")
                                trigger.press("Enter")
                                expect(trigger).to_have_attribute("aria-expanded", "true")
                                expect(target).to_have_attribute("aria-busy", "false")
                                choices = target.locator("button")
                                expect(choices).to_have_count(2)
                                first = choices.filter(has_text="Invoice-only description")
                                next_choice = choices.filter(has_text="Second invoice line")
                                tab_to(page, first)
                                page.keyboard.press("Tab")
                                details = first.locator("xpath=..").locator("details")
                                summary_control = details.locator("summary")
                                expect(summary_control).to_have_text(summary)
                                expect(summary_control).to_be_focused()
                                page.keyboard.press("Enter")
                                expect(details).to_have_attribute("open", "")
                                expect(details).to_contain_text("Internal <note>")
                                expect(details).to_contain_text("Synthetic site")
                                expect(details.locator("note")).to_have_count(0)
                                expect(details.locator("input, textarea, select, [name]")).to_have_count(0)
                                page.keyboard.press("Shift+Tab")
                                expect(first).to_be_focused()
                                page.keyboard.press("Enter")
                                expect(next_choice).to_be_focused()
                                # Live input values may be assigned as properties, not attributes.
                                rows = page.locator("#invoice-lines tbody tr")
                                expect(rows).to_have_count(1)
                                row = rows.first
                                expect(row.locator('[name="line_source_id"]')).to_have_value(self.event["event_id"])
                                expect(row.locator('[name="line_description"]')).to_have_value("Invoice-only description")
                                expect(row.locator("details")).to_contain_text("Internal <note>")
                                self.assertNotIn("Internal", row.locator('[name="line_description"]').input_value())
                                page.keyboard.press("Enter")
                                expect(trigger).to_be_focused()
                                expect(rows).to_have_count(2)
                                expect(rows.nth(1).locator('[name="line_source_id"]')).to_have_value(second["event_id"])
                                trigger.press("Enter")
                                expect(status).to_contain_text(all_selected)
                                expect(choices).to_have_count(0)
                                expect(rows).to_have_count(2)
                    self.assertEqual(before, self.calendar.path.read_bytes())
                    # Server-backed denial after a reader's contact authorization is revoked.
                    self.contacts.share(self.contact["contact_id"], ["reader"], "owner")
                    self.calendar.share(self.event["event_id"], {"reader": "read"}, "owner")
                    self.collections.update_sharing("default", {"reader": "read"}, "owner")
                    context, page = open_editor(browser, self.reader, "en", 1280)
                    with context:
                        trigger = page.locator("#load-appointment-lines")
                        target = page.locator("#appointment-results")
                        trigger.press("Enter")
                        expect(target.locator("button")).to_have_count(1)
                        self.contacts.share(self.contact["contact_id"], [], "owner")
                        trigger.press("Enter")
                        expect(page.locator("#appointment-results-status")).to_contain_text("Appointment access is unavailable")
                        expect(target.locator("button, details")).to_have_count(0)
                        expect(trigger).to_be_focused()
                    # Keyboard selection alone never creates a draft. Now explicitly save
                    # a fixture through the ordinary HTTP action, and reopen its real editor.
                    self.assertFalse(any((self.root / ".simpleoffice-meta/invoices").glob("*.json")))
                    from tests.test_einvoice_phase4 import SELLER, _form
                    form = _form()
                    form["action"] = "save_draft"
                    for key, values in (("line_source_type", ["calendar_event"] * 2),
                                        ("line_source_id", [self.event["event_id"], second["event_id"]]),
                                        ("line_description", ["Edited first", "Edited second"]),
                                        ("line_quantity", ["2", "1"]), ("line_net_price", ["75", "20"]),
                                        ("line_vat_rate", ["19", "19"])):
                        form.setlist(key, values)
                    with patch("app.business_documents.business_settings", return_value=dict(SELLER)), \
                         patch("app.business_documents._business_template_choices", return_value=[{"template_id": "test"}]), \
                         patch("app.business_documents._business_template", return_value={"template_id": "test"}):
                        saved = self.client.post(original_editor, data=form,
                                                 headers=self._csrf_headers(self.client, original_editor))
                        self.assertEqual(302, saved.status_code)
                        draft_editor = original_editor + "?invoice_id=" + saved.headers["Location"].rsplit("/", 1)[-1]
                        for width, language in ((390, "de"), (1280, "en")):
                            context, page = open_editor(browser, self.client, language, width, draft_editor)
                            with context:
                                rows = page.locator("#invoice-lines tbody tr")
                                expect(rows).to_have_count(2)
                                expect(page.locator("#appointment-results-panel")).not_to_be_visible()
                                for idx, event, edited, note in ((0, self.event, "Edited first", "Internal <note>"),
                                    (1, second, "Edited second", "Second internal note")):
                                    row = rows.nth(idx)
                                    expect(row.locator('[name="line_source_type"]')).to_have_value("calendar_event")
                                    expect(row.locator('[name="line_source_id"]')).to_have_value(event["event_id"])
                                    expect(row.locator('[name="line_description"]')).to_have_value(edited)
                                    details = row.locator("details[data-appointment-original]")
                                    expect(details).to_have_count(1)
                                    details.locator("summary").press("Enter")
                                    expect(details).to_have_attribute("open", "")
                                    expect(details).to_contain_text(note)
                                    expect(details.locator("input, textarea, select, [name]")).to_have_count(0)
                                page.reload()
                                expect(rows.first.locator('[name="line_source_id"]')).to_have_value(self.event["event_id"])
                                expect(rows.first.locator('[name="line_description"]')).to_have_value("Edited first")
                                expect(rows.first.locator("details[data-appointment-original]")).to_contain_text("Internal <note>")
            finally:
                server.shutdown(); thread.join(timeout=5)
        # The owner-side keyboard actions and explicit draft save do not edit
        # calendar originals; the only calendar change was the permission fixture.
        original = self.calendar.get(self.event["event_id"], "owner")
        self.assertEqual("Internal <note>\nline two", original["reason"])
        self.assertEqual("2026-03-01T10:00", original["start"])
        self.assertEqual("2026-03-01T11:00", original["end"])
        self.assertNotEqual(before, self.calendar.path.read_bytes())
        self.assertEqual(1, len(list((self.root / ".simpleoffice-meta/invoices").glob("*.json"))))
