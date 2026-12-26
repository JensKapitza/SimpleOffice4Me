import io
import json
import tempfile
import unittest
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app import app
from app import app_config_store
from app import db as database
from app.calendar_store import CalendarStore
from app.calendar_collections import CalendarCollections
from app.contact_store import ContactStore
from app.chat_store import ChatStore
from app.mail_client import MailStore


class CalendarWebTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.saved = {
            key: app.config.get(key)
            for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING")
        }
        app.config.update(
            TESTING=True,
            DATABASE=str(Path(self.temp.name) / "calendar.sqlite"),
            DOCUMENT_ROOT=str(Path(self.temp.name) / "documents"),
        )
        patcher = patch.object(
            app_config_store, "settings_path",
            return_value=Path(self.temp.name) / "app-config.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        with app.app_context():
            database.ensure_auth_database()
        self.client = app.test_client()
        self.client.post(
            "/auth/register",
            data={"username": "jens", "password": "sicheres-passwort"},
        )
        self.client.post(
            "/auth/login",
            data={"username": "jens", "password": "sicheres-passwort"},
        )
        with self.client.session_transaction() as session:
            # The calendar suite checks German copy; keep it independent of
            # the application's configurable anonymous-session default.
            session["simpleoffice_language"] = "de"

    def tearDown(self):
        app.config.update(self.saved)
        self.temp.cleanup()

    def test_calendar_contact_selects_have_distinct_labels_and_keep_selected_ids(self):
        from bs4 import BeautifulSoup

        root = app.config["DOCUMENT_ROOT"]
        contacts = ContactStore(root)
        alpha = contacts.upsert({"display_name": "Alex Demo", "company": "Alpha & Co"}, "jens")
        beta = contacts.upsert({"display_name": "Alex Demo", "company": "Beta"}, "jens")
        hidden = contacts.upsert({"display_name": "Alex Demo", "company": "Nicht sichtbar"}, "other")
        store = CalendarStore(root)
        first = store.add("Termin A", "Test", "2026-08-10T10:00", "", alpha["contact_id"], "jens")
        second = store.add("Termin B", "Test", "2026-08-11T10:00", "", beta["contact_id"], "jens")
        expected = {"create-contact": "",
                    "edit-contact-" + first["event_id"]: alpha["contact_id"],
                    "edit-contact-" + second["event_id"]: beta["contact_id"]}
        for language, label, empty in (
            ("de", "Kunde / Kontakt", "Ohne Kontakt"),
            ("en", "Customer / contact", "No contact"),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.client.get("/documents/calendar?month=2026-08")
                self.assertEqual(200, response.status_code)
                page = BeautifulSoup(response.data, "html.parser")
                fields = page.select('select[name="contact_id"]')
                self.assertCountEqual(expected, [field.get("id") for field in fields])
                for field in fields:
                    labels = page.find_all("label", attrs={"for": field["id"]})
                    self.assertEqual([label], [item.get_text(strip=True) for item in labels])
                    self.assertIs(field.find_parent("form"), labels[0].find_parent("form"))
                    options = {item["value"]: item.get_text(strip=True) for item in field.find_all("option")}
                    self.assertEqual({"": empty, alpha["contact_id"]: "Alex Demo · Alpha & Co",
                                      beta["contact_id"]: "Alex Demo · Beta"}, options)
                    self.assertNotIn(hidden["contact_id"], options)
                    selected = field.select_one("option[selected]") or field.find("option")
                    self.assertEqual(expected[field["id"]], selected["value"])
        changed = self.client.post(f"/documents/calendar/{first['event_id']}", data={
            "title": first["title"], "reason": first["reason"], "start": first["start"], "end": first["end"],
            "contact_id": beta["contact_id"], "visibility": "private",
        })
        self.assertEqual(302, changed.status_code)
        saved = store.get(first["event_id"], "jens")
        self.assertEqual(beta["contact_id"], saved["contact_id"])
        self.assertEqual((first["start"], first["end"]), (saved["start"], saved["end"]))

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_CALENDAR_CONTACT_BROWSER") == "1",
                         "run the named calendar contact keyboard gate")
    def test_calendar_contact_picker_keyboard_at_mobile_and_desktop_widths(self):
        from threading import Thread

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        root = app.config["DOCUMENT_ROOT"]
        contacts = ContactStore(root)
        alpha = contacts.upsert({"display_name": "Alex Demo", "company": "Alpha"}, "jens")
        beta = contacts.upsert({"display_name": "Alex Demo", "company": "Beta"}, "jens")
        event = CalendarStore(root).add("Demo-Termin", "Test", "2026-08-10T10:00", "", alpha["contact_id"], "jens")
        CalendarStore(root).add("Zweiter Testtermin", "Test", "2026-08-11T10:00", "", beta["contact_id"], "jens")

        def billing_control_labels(page, lang):
            names = ("appointment_type", "attendance", "billable", "billing_description",
                     "billing_quantity", "billing_net_price", "billing_vat_rate", "billing_currency")
            labels = (("Terminart", "Wahrnehmung", "Diesen Termin abrechnen", "Leistungsbeschreibung",
                       "Menge", "Netto-Preis", "MwSt.", "Währung") if lang == "de" else
                      ("Appointment type", "Attendance", "Bill this appointment", "Invoice description",
                       "Quantity", "Net price", "VAT", "Currency"))
            groups = page.locator('fieldset:has([name="appointment_type"])')
            expect(groups).to_have_count(3)
            ids = set()
            for group in groups.all():
                for name, label in zip(names, labels, strict=True):
                    field = group.locator(f'[name="{name}"]')
                    field_id = field.get_attribute("id")
                    self.assertTrue(field_id)
                    self.assertNotIn(field_id, ids)
                    ids.add(field_id)
                    associated = group.locator(f'label[for="{field_id}"]')
                    expect(associated).to_have_count(1)
                    expect(associated).to_contain_text(label)
                    self.assertTrue(field.evaluate("el => [...el.labels].some(label => label.htmlFor === el.id)"))
            self.assertEqual(24, len(ids))

        def toggle_billable_by_keyboard(page, scope):
            checkbox = scope.locator('[name="billable"]')
            expect(checkbox).to_be_visible()
            expect(checkbox).not_to_be_checked()
            for _ in range(120):
                page.keyboard.press("Tab")
                if checkbox.evaluate("el => document.activeElement === el"):
                    break
            expect(checkbox).to_be_focused()
            page.keyboard.press("Space")
            expect(checkbox).to_be_checked()

        def select_by_keyboard(field, company, value):
            expect(field.locator(f'option[value="{value}"]')).to_have_text(f"Alex Demo · {company}")
            values = field.locator("option").evaluate_all("(options) => options.map(option => option.value)")
            field.focus()
            expect(field).to_be_focused()
            field.press("Home")
            for _ in range(values.index(value)):
                field.press("ArrowDown")
            expect(field).to_have_value(value)

        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as runtime, runtime.chromium.launch() as browser:
                    for width, language, label in ((390, "de", "Kunde / Kontakt"), (1280, "en", "Customer / contact")):
                        with self.subTest(width=width, language=language), browser.new_context(
                            viewport={"width": width, "height": 850}, service_workers="block",
                        ) as context:
                            with self.client.session_transaction() as state:
                                state["simpleoffice_language"] = language
                            cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
                            cookie = self.client.get_cookie(cookie_name)
                            context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                            page = context.new_page()
                            page.goto(origin + "/documents/calendar?month=2026-08")
                            page.locator('[data-calendar-tab="booking"]').press("Enter")
                            create = page.locator("#calendar-actions").get_by_label(label, exact=True)
                            expect(create).to_have_attribute("id", "create-contact")
                            expect(create).to_have_accessible_name(label)
                            expect(create).to_have_value("")
                            select_by_keyboard(create, "Alpha", alpha["contact_id"])
                            billing_control_labels(page, language)
                            toggle_billable_by_keyboard(page, page.locator("#calendar-actions"))
                            page.locator('[data-calendar-tab="calendar"]').press("Enter")
                            modal_id = "calendar-event-" + event["event_id"]
                            modal = page.locator("#" + modal_id)
                            # Bootstrap activates its focus trap when the fade
                            # finishes, not when the dialog first becomes visible.
                            modal.evaluate("""el => {
                                el.removeAttribute('data-test-calendar-modal-shown');
                                el.addEventListener('shown.bs.modal', () => {
                                    el.setAttribute('data-test-calendar-modal-shown', '1');
                                }, {once: true});
                            }""")
                            page.locator(f'#calendar-event-list [data-bs-target="#{modal_id}"]').press("Enter")
                            expect(modal).to_have_attribute("data-test-calendar-modal-shown", "1")
                            edit = page.locator("#" + modal_id).get_by_label(label, exact=True)
                            expect(edit).to_have_attribute("id", "edit-contact-" + event["event_id"])
                            expect(edit).to_have_accessible_name(label)
                            expect(edit).to_have_value(alpha["contact_id"])
                            select_by_keyboard(edit, "Beta", beta["contact_id"])
                            toggle_billable_by_keyboard(page, page.locator("#" + modal_id))
                            expect(create).to_have_value(alpha["contact_id"])
                            expect(page.locator('#calendar-actions [name="billable"]')).to_be_checked()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertEqual(alpha["contact_id"], CalendarStore(root).get(event["event_id"], "jens")["contact_id"])

    def test_calendar_page_exposes_ics_import_and_export(self):
        response = self.client.get("/documents/calendar")

        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn('action="/documents/calendar/import"', body)
        self.assertIn('name="calendar_file"', body)
        self.assertIn('accept=".ics,text/calendar"', body)
        self.assertIn('/documents/calendar/export.ics', body)

    def test_calendar_page_exposes_external_booking_url(self):
        response = self.client.get("/documents/calendar")

        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn('id="external-booking-url"', body)
        self.assertIn('value="http://localhost/documents/calendar/book"', body)
        self.assertIn("Link kopieren", body)
        self.assertIn("Buchungsseite öffnen", body)
        self.assertIn("Vor dem Teilen die Buchung aktivieren", body)

    def test_web_deleted_event_is_visible_and_restorable_with_caldav_sync(self):
        store = CalendarStore(app.config["DOCUMENT_ROOT"])
        event = store.add("Wiederfinden", "Testinhalt", "2026-08-10T10:00", "2026-08-10T11:00", "", "jens")
        self.client.post(f'/documents/calendar/{event["event_id"]}/delete')

        page = self.client.get("/documents/calendar")
        body = page.get_data(as_text=True)
        self.assertIn("Gelöschte Termine (1)", body)
        self.assertIn("Wiederfinden", body)
        self.assertIn('action="/documents/calendar/' + event["event_id"] + '/restore"', body)
        self.assertIn("Kalender: Persönlich", body)

        restored = self.client.post(f'/documents/calendar/{event["event_id"]}/restore', follow_redirects=True)

        self.assertIn("Kalendertermin wiederhergestellt", restored.get_data(as_text=True))
        self.assertEqual("active", store.get(event["event_id"], "jens")["status"])
        changes, _ = CalendarCollections(app.config["DOCUMENT_ROOT"]).sync_changes("default", "jens")
        self.assertTrue(any(change["resource"] == f'{event["event_id"]}.ics' and not change["deleted"] for change in changes))

    def test_public_booking_company_field_uses_valid_autocomplete(self):
        CalendarStore(app.config["DOCUMENT_ROOT"]).save_booking_settings(
            True, 60, "09:00", "10:00", "jens", "Europe/Berlin"
        )

        response = self.client.get("/documents/calendar/book?date=2026-08-10")

        self.assertEqual(200, response.status_code)
        self.assertIn(
            'id="booking-company" maxlength="160" autocomplete="off"',
            response.get_data(as_text=True),
        )

    def test_appointment_type_is_optional_free_text_and_billable_after_creation(self):
        contact = ContactStore(Path(app.config["DOCUMENT_ROOT"])).upsert(
            {"display_name": "Kunde Termin", "email": "termin@example.test"}, "jens",
        )
        created = self.client.post("/documents/calendar", data={
            "title": "Vor-Ort-Termin", "reason": "Bestandsaufnahme",
            "start": "2026-08-10T10:00", "end": "2026-08-10T11:00",
            "contact_id": contact["contact_id"], "visibility": "private",
            "owner": "jens", "calendar_id": "default",
        })
        self.assertEqual(302, created.status_code)
        store = CalendarStore(app.config["DOCUMENT_ROOT"])
        event = store.events("jens")[0]
        self.assertEqual("", event["appointment_type"])

        changed = self.client.post(f"/documents/calendar/{event['event_id']}", data={
            "title": event["title"], "reason": event["reason"], "start": event["start"],
            "end": event["end"], "contact_id": contact["contact_id"], "visibility": "private",
            "calendar_id": "default", "appointment_type": "Freie Sonderberatung",
            "attendance": "both_attended", "billable": "1",
            "billing_description": "Individuelle Beratung", "billing_quantity": "2",
            "billing_net_price": "75", "billing_vat_rate": "19", "billing_currency": "EUR",
        })
        self.assertEqual(302, changed.status_code)
        event = store.get(event["event_id"], "jens")
        self.assertEqual("Freie Sonderberatung", event["appointment_type"])
        self.assertTrue(event["billing"]["billable"])

        candidates = self.client.get(
            f"/documents/business/contacts/{contact['contact_id']}/appointment-invoice-candidates.json"
        )
        self.assertEqual(200, candidates.status_code)
        item = candidates.get_json()["items"][0]
        self.assertEqual(event["event_id"], item["source_id"])
        self.assertEqual("75", item["net_price"])

    def test_calendar_invitation_uses_search_and_contact_recipient(self):
        contact = ContactStore(Path(app.config["DOCUMENT_ROOT"])).upsert(
            {"display_name": "Erika Beispiel", "email": "erika@example.test"},
            "jens",
        )
        event = CalendarStore(app.config["DOCUMENT_ROOT"]).add(
            "Beratung", "Projekt besprechen", "2026-08-10T10:00", "",
            contact["contact_id"], "jens",
        )
        secret = app.config["SECRET_KEY"]
        MailStore(
            app.config["DOCUMENT_ROOT"],
            secret.encode("utf-8") if isinstance(secret, str) else bytes(secret),
        ).save_account(
            "jens",
            {
                "host": "imap.example.test",
                "username": "jens@example.test",
                "smtp_host": "smtp.example.test",
                "smtp_from": "jens@example.test",
            },
            "secret-password",
            True,
        )

        response = self.client.get("/documents/calendar")

        self.assertEqual(200, response.status_code)
        body = response.get_data(as_text=True)
        self.assertIn('id="calendar-invite-event-search"', body)
        self.assertIn("Beratung · Erika Beispiel · 2026-08-10T10:00", body)
        self.assertIn('value="erika@example.test"', body)
        self.assertIn("Diesen Termin per E-Mail versenden", body)
        self.assertIn(event["event_id"], body)

    def test_calendar_page_exposes_optional_google_sync_without_secrets(self):
        config = json.dumps({"jens": {"client_id": "client", "client_secret": "very-secret", "refresh_token": "refresh-secret", "calendar_id": "primary", "target_calendar_id": "default"}})
        with app.app_context():
            app_config_store.put_secret("marketplace", "google_calendar_accounts_json", config)
        response = self.client.get("/documents/calendar")
        body = response.get_data(as_text=True)
        self.assertEqual(200, response.status_code)
        self.assertIn("Google Kalender sicher abgleichen", body)
        self.assertIn("Nur prüfen", body)
        self.assertIn("primary", body)
        self.assertNotIn("very-secret", body)
        self.assertNotIn("refresh-secret", body)

    def test_invalid_google_sync_configuration_does_not_break_calendar_page(self):
        with app.app_context():
            app_config_store.put_secret("marketplace", "google_calendar_accounts_json", "{")
        response = self.client.get("/documents/calendar")
        self.assertEqual(200, response.status_code)
        self.assertIn("Konfigurationsfehler", response.get_data(as_text=True))

    def test_uploaded_ics_is_imported_for_logged_in_user(self):
        payload = (
            b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:web-import-1\r\n"
            b"SUMMARY:Importierter Termin\r\nDTSTART:20260810T100000\r\n"
            b"DTEND:20260810T110000\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )

        response = self.client.post(
            "/documents/calendar/import",
            data={"calendar_file": (io.BytesIO(payload), "google-kalender.ics")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )

        self.assertEqual(200, response.status_code)
        self.assertIn("1 Kalendertermin(e) importiert.", response.get_data(as_text=True))
        events = CalendarStore(app.config["DOCUMENT_ROOT"]).events("jens")
        self.assertEqual(["web-import-1"], [event.get("source_uid") for event in events])
        self.assertEqual("private", events[0]["visibility"])

    def test_calendar_page_offers_collections_filters_and_participants(self):
        CalendarCollections(app.config["DOCUMENT_ROOT"]).create("Team", "jens", calendar_id="team")
        event = CalendarStore(app.config["DOCUMENT_ROOT"]).add("Planung", "Projekt", "2026-08-10T10:00", "", "", "jens", calendar_id="team")
        response = self.client.get("/documents/calendar")
        body = response.get_data(as_text=True)
        self.assertEqual(200, response.status_code)
        self.assertIn("Mehrere Kalender und CalDAV", body); self.assertIn("Neuen Kalender anlegen", body)
        self.assertIn("name = 'calendar_id'", body); self.assertIn("Teilnehmer speichern", body)
        self.assertIn(event["event_id"], body); self.assertIn("Team", body)

    def test_calendar_page_accepts_legacy_event_without_access_fields(self):
        event = CalendarStore(app.config["DOCUMENT_ROOT"]).add(
            "Alttermin", "Vor Freigaben angelegt", "2026-08-10T10:00", "", "", "jens"
        )
        store = CalendarStore(app.config["DOCUMENT_ROOT"])
        data = store._read()
        legacy = next(item for item in data["events"] if item["event_id"] == event["event_id"])
        legacy.pop("access", None)
        legacy.pop("managers", None)
        store.path.write_text(json.dumps(data), encoding="utf-8")
        with app.app_context():
            db = database.get_db()
            db.execute("INSERT INTO user (username, password) VALUES (?, ?)", ("zweiter-user", "unused"))
            db.commit()

        response = self.client.get("/documents/calendar")

        self.assertEqual(200, response.status_code)
        self.assertIn("Alttermin", response.get_data(as_text=True))

    def test_web_can_create_event_in_collection_and_update_participants(self):
        calendars = CalendarCollections(app.config["DOCUMENT_ROOT"]); calendars.create("Team", "jens", calendar_id="team")
        created = self.client.post("/documents/calendar", data={"calendar_id": "team", "owner": "jens", "title": "Planung", "reason": "Projekt", "start": "2026-08-10T10:00", "end": "2026-08-10T11:00", "visibility": "private"}, follow_redirects=True)
        self.assertEqual(200, created.status_code)
        event = CalendarStore(app.config["DOCUMENT_ROOT"]).events("jens")[0]
        self.assertEqual("team", event["calendar_id"])
        participants = self.client.post(f'/documents/calendar/{event["event_id"]}/participants', data={"participants": "amy@example.test|Amy|required|accepted|ja"}, follow_redirects=True)
        self.assertEqual(200, participants.status_code)
        saved = CalendarStore(app.config["DOCUMENT_ROOT"]).get(event["event_id"], "jens")
        self.assertEqual(["amy@example.test"], [row["email"] for row in saved["participants"]])

    def test_web_creates_and_edits_rfc_event_metadata(self):
        created = self.client.post("/documents/calendar", data={
            "calendar_id": "default", "owner": "jens", "title": "Workshop", "reason": "Planung",
            "start": "2026-08-10T10:00", "end": "2026-08-10T11:00", "visibility": "private",
            "ical_status": "tentative", "transparency": "transparent", "classification": "confidential",
            "priority": "2", "location": "Raum 4", "event_url": "https://calendar.example/workshop",
            "resources": "Beamer, Whiteboard",
            "conferences": "https://meet.example/workshop | Video | audio,video,chat",
        }, follow_redirects=True)
        self.assertEqual(200, created.status_code)
        event = CalendarStore(app.config["DOCUMENT_ROOT"]).events("jens")[0]
        self.assertEqual("tentative", event["ical_status"])
        self.assertEqual("transparent", event["transparency"])
        self.assertEqual(["Beamer", "Whiteboard"], event["resources"])
        self.assertEqual(["audio", "chat", "video"], event["conferences"][0]["features"])
        body = created.get_data(as_text=True)
        self.assertIn("Terminstatus und Interoperabilität", body)
        self.assertIn("Konferenz öffnen", body)

    def test_web_creates_displays_and_edits_recurring_event(self):
        created = self.client.post("/documents/calendar", data={"calendar_id": "default", "owner": "jens", "title": "Jour fixe", "reason": "Planung", "start": "2026-08-03T09:00", "end": "2026-08-03T10:00", "visibility": "private", "rrule": "FREQ=WEEKLY;COUNT=3", "recurrence_timezone": "Europe/Berlin"}, follow_redirects=True)
        self.assertEqual(200, created.status_code)
        event = CalendarStore(app.config["DOCUMENT_ROOT"]).events("jens")[0]
        self.assertEqual("FREQ=WEEKLY;COUNT=3", event["recurrence"]["rrule"])
        page = self.client.get("/documents/calendar?month=2026-08")
        body = page.get_data(as_text=True)
        self.assertEqual(200, page.status_code); self.assertEqual(3, body.count('data-recurrence-id="2026-08-'))
        self.assertIn("Terminserie nach RFC 5545", body); self.assertIn("Einzelne Instanz verschieben oder absagen", body)
        changed = self.client.post(f'/documents/calendar/{event["event_id"]}/occurrence', data={"recurrence_id": "2026-08-10T09:00+02:00", "occurrence_status": "cancelled", "expected_updated_at": event["updated_at"]}, follow_redirects=True)
        self.assertIn("Einzelne Serieninstanz revisionssicher geändert.", changed.get_data(as_text=True))
        page = self.client.get("/documents/calendar?month=2026-08")
        self.assertEqual(2, page.get_data(as_text=True).count('data-recurrence-id="2026-08-'))

    def test_web_recurrence_conflict_is_reported_without_overwrite(self):
        store = CalendarStore(app.config["DOCUMENT_ROOT"]); event = store.add("Serie", "Test", "2026-08-03T09:00", "2026-08-03T10:00", "", "jens")
        stale = event["updated_at"]
        store.update(event["event_id"], "Extern geändert", "Test", event["start"], event["end"], "", "jens", "private", "", [])
        response = self.client.post(f'/documents/calendar/{event["event_id"]}/recurrence', data={"rrule": "FREQ=DAILY;COUNT=2", "recurrence_timezone": "Europe/Berlin", "expected_updated_at": stale}, follow_redirects=True)
        self.assertIn("changed concurrently", response.get_data(as_text=True))
        self.assertEqual({}, store.get(event["event_id"], "jens").get("recurrence", {}))

    def test_web_creates_lists_acknowledges_and_snoozes_local_reminders(self):
        now = datetime.now(timezone.utc)
        store = CalendarStore(app.config["DOCUMENT_ROOT"])
        event = store.add("Zeitnaher Termin", "Test", (now + timedelta(minutes=30)).isoformat(timespec="seconds"), (now + timedelta(hours=1)).isoformat(timespec="seconds"), "", "jens")
        created = self.client.post(
            f'/documents/calendar/{event["event_id"]}/alarms',
            data={"description": "Jetzt vorbereiten", "minutes": "15", "direction": "before", "related": "start", "expected_updated_at": event["updated_at"]},
            follow_redirects=True,
        )
        body = created.get_data(as_text=True)
        self.assertEqual(200, created.status_code)
        self.assertIn("Lokale Kalendererinnerung gespeichert", body)
        self.assertIn("Jetzt vorbereiten", body)
        self.assertIn("Lokale Erinnerungen nach RFC 5545", body)
        saved = store.get(event["event_id"], "jens")
        alarm_uid = saved["alarms"][0]["uid"]

        api = self.client.get("/documents/calendar/reminders.json")
        self.assertEqual(200, api.status_code)
        self.assertEqual(alarm_uid, api.get_json()["reminders"][0]["alarm_uid"])

        snoozed = self.client.post(f'/documents/calendar/{event["event_id"]}/alarms/snooze', data={"alarm_uid": alarm_uid, "minutes": "5"}, follow_redirects=True)
        self.assertIn("Erinnerung wurde verschoben.", snoozed.get_data(as_text=True))
        related = [item for item in store.get(event["event_id"], "jens")["alarms"] if item.get("relation") == "SNOOZE"]
        self.assertEqual(1, len(related))

        acknowledged = self.client.post(f'/documents/calendar/{event["event_id"]}/alarms/acknowledge', data={"alarm_uid": related[0]["uid"]}, follow_redirects=True)
        self.assertIn("Erinnerung bestätigt.", acknowledged.get_data(as_text=True))

    def test_web_alarm_conflict_and_invalid_query_do_not_overwrite(self):
        store = CalendarStore(app.config["DOCUMENT_ROOT"])
        event = store.add("Termin", "Test", "2026-08-10T10:00:00+02:00", "2026-08-10T11:00:00+02:00", "", "jens")
        stale = event["updated_at"]
        store.update(event["event_id"], "Geändert", "Test", event["start"], event["end"], "", "jens", "private", "", [])
        response = self.client.post(f'/documents/calendar/{event["event_id"]}/alarms', data={"description": "Alt", "minutes": "10", "direction": "before", "related": "start", "expected_updated_at": stale}, follow_redirects=True)
        self.assertIn("changed concurrently", response.get_data(as_text=True))
        self.assertEqual([], store.get(event["event_id"], "jens").get("alarms", []))
        invalid = self.client.get("/documents/calendar/reminders.json?from=2026-01-01T00:00:00Z&to=2026-03-01T00:00:00Z")
        self.assertEqual(400, invalid.status_code)
        self.assertIn("at most 31 days", invalid.get_json()["error"])


    def test_calendar_can_create_linked_simpleoffice_video_chat(self):
        with app.app_context():
            db = database.get_db()
            db.execute(
                "INSERT INTO user (username, password) VALUES (?, ?)",
                ("amy", "unused"),
            )
            db.commit()

        page = self.client.get("/documents/calendar")
        body = page.get_data(as_text=True)
        self.assertEqual(200, page.status_code)
        self.assertIn("Videochat-Termin erstellen", body)
        self.assertIn("video_chat_users", body)
        self.assertIn("Videotermin", body)

        created = self.client.post(
            "/documents/calendar",
            data={
                "calendar_id": "default",
                "owner": "jens",
                "title": "Video-Beratung",
                "reason": "Projekt per Video besprechen",
                "start": "2026-08-10T10:00",
                "end": "2026-08-10T11:00",
                "visibility": "private",
                "appointment_type": "Videotermin",
                "create_video_chat": "1",
                "video_chat_users": "amy",
            },
            follow_redirects=True,
        )
        self.assertEqual(200, created.status_code)
        self.assertIn(
            "Kalendertermin gespeichert und SimpleOffice-Videochat erstellt.",
            created.get_data(as_text=True),
        )

        store = CalendarStore(app.config["DOCUMENT_ROOT"])
        event = store.events("jens")[0]
        self.assertEqual("Videotermin", event["appointment_type"])
        self.assertEqual(1, len(event["conferences"]))
        conference = event["conferences"][0]
        self.assertEqual("SimpleOffice Videochat", conference["label"])
        self.assertEqual(["audio", "chat", "video"], conference["features"])
        self.assertTrue(
            conference["uri"].startswith(
                "http://localhost/chat/rooms/"
            )
        )

        room_id = conference["uri"].rstrip("/").rsplit("/", 1)[-1]
        participants = {
            row["username"]
            for row in ChatStore(app.config["DOCUMENT_ROOT"]).participants(room_id)
        }
        self.assertEqual({"jens", "amy"}, participants)
        self.assertIn(
            'CONFERENCE;FEATURE=AUDIO,CHAT,VIDEO;LABEL="SimpleOffice Videochat":'
            "http://localhost/chat/rooms/",
            store.export_ics("jens"),
        )

    def test_calendar_video_chat_rejects_disabled_local_user(self):
        with app.app_context():
            db = database.get_db()
            db.execute(
                "INSERT INTO user (username, password, is_disabled) VALUES (?, ?, ?)",
                ("disabled-user", "unused", 1),
            )
            db.commit()

        response = self.client.post(
            "/documents/calendar",
            data={
                "calendar_id": "default",
                "owner": "jens",
                "title": "Video mit gesperrtem Konto",
                "reason": "Test",
                "start": "2026-08-10T10:00",
                "end": "2026-08-10T11:00",
                "visibility": "private",
                "create_video_chat": "1",
                "video_chat_users": "disabled-user",
            },
            follow_redirects=True,
        )
        self.assertEqual(200, response.status_code)
        self.assertIn(
            "Unbekannter lokaler Videochat-Teilnehmer.",
            response.get_data(as_text=True),
        )
        self.assertEqual([], CalendarStore(app.config["DOCUMENT_ROOT"]).events("jens"))

    def test_calendar_video_chat_requires_another_local_user(self):
        response = self.client.post(
            "/documents/calendar",
            data={
                "calendar_id": "default",
                "owner": "jens",
                "title": "Video ohne Teilnehmer",
                "reason": "Test",
                "start": "2026-08-10T10:00",
                "end": "2026-08-10T11:00",
                "visibility": "private",
                "create_video_chat": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(200, response.status_code)
        self.assertIn(
            "mindestens einen weiteren lokalen Benutzer",
            response.get_data(as_text=True),
        )
        self.assertEqual([], CalendarStore(app.config["DOCUMENT_ROOT"]).events("jens"))


if __name__ == "__main__":
    unittest.main()
