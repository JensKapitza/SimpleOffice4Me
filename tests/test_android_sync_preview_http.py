"""Authenticated preview and signed reconciliation contracts, using synthetic data."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
import time

from app import app
from app.android_managed_snapshot import principal_id
from app.android_sync_calendar_import import apply_new_calendar_events
from app.android_sync_reconcile import Decision, reconcile
from app.android_sync_review import StaleReview, confirm_review, issue_review, prepare_batch
from app.android_sync_targets import PROVIDER, inspect_target, source_key
from app.calendar_collections import CalendarCollections
from app.contact_store import ContactStore
from app.db import get_db
from tests.http_api_fixture import CsrfMetadata, PublicHttpTestCase

ORIGIN = "http://127.0.0.1:8765"
PAGE = "/android/device-sources/"
APK = {"User-Agent": "TestBrowser SimpleOffice4Me-Android/1"}


def contact(row_id="source:1"):
    return {"id": row_id, "name": "Same Name", "first_name": "", "last_name": "",
            "phones": ["555-1234", "555-2345"], "emails": [], "birthday": "--02-29"}


def event(**changes):
    return {"id": "event:1", "title": "Synthetic", "start": "2026-03-29", "end": "2026-03-30",
            "all_day": True, "timezone": "Europe/Berlin", "location": "", **changes}


def payload(rows, office="personal"):
    return {"enrollment": "a" * 64, "android_scope": "account:fixture", "office_scope": office, "rows": rows}


class AndroidImportReviewHttpFixture(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.mobile = app.test_client()
        parser = CsrfMetadata()
        parser.feed(self.mobile.get("/auth/login", base_url=ORIGIN, headers=APK).get_data(as_text=True))
        response = self.mobile.post("/auth/login", base_url=ORIGIN,
                                    headers={**APK, "X-CSRF-Token": parser.token},
                                    data={"username": "owner", "password": "test-only-api-password"})
        self.assertEqual(302, response.status_code)
        page = self.mobile.get(PAGE, base_url=ORIGIN, headers=APK)
        parser = CsrfMetadata()
        parser.feed(page.get_data(as_text=True))
        self.headers = {**APK, "X-CSRF-Token": parser.token}

    def review(self, source, body, *, headers=None, origin=ORIGIN):
        return self.mobile.post(PAGE + "import-review/" + source, base_url=origin, json=body,
                                headers=self.headers if headers is None else headers)

    def commit_contacts(self, body, token, *, headers=None):
        return self.mobile.post(PAGE + "import-commit/contacts", base_url=ORIGIN,
                                headers=self.headers if headers is None else headers,
                                json={"batch": body, "review": token})

    def _compare(self, source, body, *, headers=None):
        return self.mobile.post(PAGE + "compare/" + source, base_url=ORIGIN, json=body,
                                headers=self.headers if headers is None else headers)

    def _contact_edit(self, body, token=None, *, headers=None, origin=ORIGIN):
        route = "contact-update-review" if token is None else "contact-update-commit"
        return self.mobile.post(PAGE + route, base_url=origin, headers=self.headers if headers is None else headers,
                                json=body if token is None else {"batch": body, "review": token})


class AndroidImportReviewHttpTests(AndroidImportReviewHttpFixture):
    def test_preview_keeps_contact_source_exact_and_does_not_write_or_echo(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        store = ContactStore(root)
        row = contact()
        body = payload([row, contact("source:2")])
        self.assertFalse(store.contacts_path.exists())
        empty = self.review("contacts", body)
        self.assertEqual(200, empty.status_code)
        self.assertEqual(2, empty.json["new"])
        self.assertEqual("private, no-store", empty.headers["Cache-Control"])
        self.assertFalse(empty.headers.getlist("Set-Cookie"))
        self.assertNotIn(row["name"], empty.get_data(as_text=True))
        self.assertNotIn(row["phones"][0], empty.get_data(as_text=True))
        self.assertFalse(store.contacts_path.exists())
        with app.test_request_context():
            principal = principal_id({"id": self._account_id(), "username": "owner"})
        key = source_key(prepare_batch("contacts", body), principal, row["id"])
        store.upsert({"display_name": row["name"]}, "owner", source={"source_id": key, "provider": PROVIDER})
        before = store.contacts_path.read_bytes()
        linked = self.review("contacts", body)
        self.assertEqual(200, linked.status_code)
        self.assertEqual((1, 1), (linked.json["linked"], linked.json["new"]))
        self.assertNotEqual(empty.json["review"], linked.json["review"])
        self.assertEqual(before, store.contacts_path.read_bytes())

    @staticmethod
    def _account_id():
        return get_db().execute("SELECT id FROM user WHERE username='owner'").fetchone()["id"]

    def test_embedded_origin_csrf_and_current_feature_are_required(self):
        body = payload([contact()])
        self.assertEqual(403, self.review("contacts", body, headers=APK).status_code)
        self.assertEqual(404, self.review("contacts", body, origin="http://127.0.0.1:9000").status_code)
        self.assertEqual(404, self.review("contacts", body, headers={**self.headers, "X-Real-IP": "192.0.2.1"}).status_code)
        self.assertEqual(422, self.review("contacts", payload([contact(), contact()])).status_code)
        self.assertEqual(413, self.review("contacts", {"oversized": "a" * 50_000}).status_code)
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET is_admin=0 WHERE id=?", (self._account_id(),))
            db.execute("INSERT INTO user_permission(user_id, feature, enabled, updated_at) VALUES (?, 'contacts', 0, 'test')",
                       (self._account_id(),))
            db.commit()
        self.assertEqual(403, self.review("contacts", body).status_code)

    def test_list_only_owned_import_destinations_and_hide_other_fields(self):
        collections = CalendarCollections(app.config["DOCUMENT_ROOT"])
        collections.create("Handy", "owner", calendar_id="own-one", description="private-description")
        collections.create("Handy", "owner", calendar_id="own-two")
        collections.create("Shared secret", "foreign", calendar_id="shared-by-other")
        collections.update_sharing("shared-by-other", {"owner": "edit"}, "foreign")
        before = collections.path.read_bytes()
        route = PAGE + "import-targets/calendar"
        response = self.mobile.post(route, base_url=ORIGIN, headers=self.headers)
        self.assertEqual(200, response.status_code)
        self.assertEqual([
            {"id": "default", "label": "Persönlich"},
            {"id": "own-one", "label": "own-one · Handy"},
            {"id": "own-two", "label": "own-two · Handy"},
        ], response.json["calendars"])
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertFalse(response.headers.getlist("Set-Cookie"))
        self.assertEqual(before, collections.path.read_bytes())
        self.assertFalse(collections.events.path.exists())
        self.assertEqual(403, self.mobile.post(route, base_url=ORIGIN, headers=APK).status_code)
        self.assertEqual(404, self.mobile.post(route, base_url=ORIGIN,
                                             headers={**self.headers, "X-Real-IP": "192.0.2.1"}).status_code)
        self.assertEqual(400, self.mobile.post(route, base_url=ORIGIN, json={}, headers=self.headers).status_code)

    def test_calendar_target_must_be_owned_even_if_shared_for_edit(self):
        c = CalendarCollections(app.config["DOCUMENT_ROOT"])
        c.create("Fixture shared calendar", "foreign", calendar_id="foreign-calendar")
        c.update_sharing("foreign-calendar", {"owner": "edit"}, "foreign")
        before = c.path.read_bytes()
        body = payload([event()], office="foreign-calendar")
        self.assertEqual(403, self.review("calendar", body).status_code)
        own = self.review("calendar", {**body, "office_scope": "default"})
        self.assertEqual(200, own.status_code)
        self.assertEqual(1, own.json["new"])
        self.assertNotIn("Synthetic", own.get_data(as_text=True))
        self.assertEqual(before, c.path.read_bytes())
        self.assertFalse(c.events.path.exists())

    def test_corrupt_store_does_not_produce_approval_to_create_duplicates(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        store.contacts_path.parent.mkdir(parents=True, exist_ok=True)
        store.contacts_path.write_bytes(b'{"contacts": [')
        response = self.review("contacts", payload([contact()]))
        self.assertEqual(409, response.status_code)
        self.assertEqual(b'{"contacts": [', store.contacts_path.read_bytes())

    def commit_calendar(self, body, token, *, headers=None):
        return self.mobile.post(PAGE + "import-commit/calendar", base_url=ORIGIN,
                                headers=self.headers if headers is None else headers,
                                json={"batch": body, "review": token})

    def test_import_button_only_appears_in_local_app_for_calendar_access(self):
        page = self.mobile.get(PAGE, base_url=ORIGIN, headers=APK)
        self.assertIn(b'data-device-source="calendar-import" disabled', page.data)
        self.assertIn(b'data-device-source="contacts-import" disabled', page.data)
        browser = self.mobile.get(PAGE, base_url=ORIGIN)
        self.assertNotIn(b'data-device-source="calendar-import"', browser.data)
        self.assertNotIn(b'data-device-source="contacts-import"', browser.data)
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET is_admin=0 WHERE id=?", (self._account_id(),))
            db.execute("INSERT INTO user_permission(user_id, feature, enabled, updated_at) VALUES (?, 'calendar', 0, 'test')",
                       (self._account_id(),))
            db.commit()
        denied = self.mobile.get(PAGE, base_url=ORIGIN, headers=APK)
        self.assertNotIn(b'data-device-source="calendar-import"', denied.data)
        self.assertIn(b'data-device-source="contacts-import" disabled', denied.data)

    def test_contact_import_keeps_phone_email_birthday_and_ignores_matching_names(self):
        from app.android_managed_snapshot import contact_rows
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        original = store.upsert({"display_name": "Same Name", "phone": "555-4321"}, "owner")
        row = {**contact(), "emails": ["one@example.test", "two@example.test"]}
        body = payload([row, contact("source:2")])
        token = self.review("contacts", body).json["review"]
        before = store.contacts_path.read_bytes()
        self.assertEqual(403, self.commit_contacts(body, token, headers=APK).status_code)
        self.assertEqual(before, store.contacts_path.read_bytes())
        confirmed = self.commit_contacts(body, token)
        self.assertEqual({"created": 2, "unchanged": 0}, confirmed.json)
        self.assertNotIn("555-2345", confirmed.get_data(as_text=True))
        items = store.contacts("owner")
        self.assertEqual(3, len(items))
        self.assertEqual("555-4321", store.get(original["contact_id"], "owner")["fields"]["phone"])
        imported = next(x for x in items if x["fields"].get("email") == "one@example.test")
        self.assertFalse(ContactStore._can_read(imported, "foreign"))
        card = store.vcard(imported["contact_id"], "owner")
        for entry in ("TEL:555-1234", "TEL:555-2345", "EMAIL:one@example.test",
                      "EMAIL:two@example.test", "BDAY:--0229"):
            self.assertIn(entry, card)
        self.assertEqual([original["contact_id"]], [record["id"] for record in
                         contact_rows(app.config["DOCUMENT_ROOT"], "owner")])
        stored = store.contacts_path.read_bytes()
        self.assertEqual(409, self.commit_contacts(body, token).status_code)
        fresh = self.review("contacts", body)
        self.assertEqual({"created": 0, "unchanged": 2}, self.commit_contacts(body, fresh.json["review"]).json)
        self.assertEqual(stored, store.contacts_path.read_bytes())

    def test_contact_import_will_not_recreate_a_deleted_link(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        batch = payload([contact()])
        first = self.review("contacts", batch)
        self.assertEqual(200, self.commit_contacts(batch, first.json["review"]).status_code)
        row, = store.contacts("owner")
        store.delete(row["contact_id"], "owner")
        archive = store.deleted_contacts_path.read_bytes()
        preview = self.review("contacts", batch)
        self.assertEqual((0, 1), (preview.json["new"], preview.json["linked"]))
        self.assertEqual({"created": 0, "unchanged": 1}, self.commit_contacts(batch, preview.json["review"]).json)
        self.assertEqual(archive, store.deleted_contacts_path.read_bytes())
        self.assertEqual([], store.contacts("owner"))

    def test_contact_schema_change_aborts_the_whole_review(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        batch = payload([contact(), contact("source:2")])
        before_schema_change = self.review("contacts", batch).json["review"]
        store.save_schema(["email", "display_name"], {}, "owner")
        before = store.contacts_path.read_bytes()
        self.assertEqual(409, self.commit_contacts(batch, before_schema_change).status_code)
        varied = payload([{**contact(), "emails": ["required@example.test"]}, contact("source:2")])
        approval = self.review("contacts", varied).json["review"]
        self.assertEqual(409, self.commit_contacts(varied, approval).status_code)
        self.assertEqual(before, store.contacts_path.read_bytes())

    def test_contact_compare_only_reports_changes_for_exact_link_without_writing(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        first = {**contact(), "emails": ["one@example.test", "two@example.test"]}
        body = payload([first])
        self.assertEqual(200, self.commit_contacts(body, self.review("contacts", body).json["review"]).status_code)
        item, = store.contacts("owner")
        baseline = item["source"]["baseline_v1"]
        self.assertEqual("in-sync", self._compare("contacts", body).json["rows"][0]["state"])
        store.patch_fields(item["contact_id"], {"birthday": "--04-03"}, "owner")
        before = store.contacts_path.read_bytes()
        proposed = payload([{**first, "phones": ["555-9000"]}])
        preview = self._compare("contacts", proposed)
        self.assertEqual(200, preview.status_code)
        self.assertEqual("private, no-store", preview.headers["Cache-Control"])
        self.assertFalse(preview.headers.getlist("Set-Cookie"))
        self.assertEqual({"id": first["id"], "state": "merge", "conflicts": [],
                          "to_android": ["birthday"], "to_office": ["phones"]}, preview.json["rows"][0])
        self.assertNotIn("555-9000", preview.get_data(as_text=True))
        self.assertNotIn(baseline["birthday"], preview.get_data(as_text=True))
        conflict = self._compare("contacts", payload([{**first, "birthday": "--05-03"}]))
        self.assertEqual({"id": first["id"], "state": "birthday-conflict", "to_android": [], "to_office": [],
                          "conflicts": [{"field": "birthday", "android": "--05-03", "office": "--04-03"}]},
                         conflict.json["rows"][0])
        other = self._compare("contacts", {**body, "enrollment": "d" * 64})
        self.assertEqual([{"id": first["id"], "state": "unlinked"}], other.json["rows"])
        self.assertEqual(403, self._compare("contacts", proposed, headers=APK).status_code)
        self.assertEqual(before, store.contacts_path.read_bytes())

    def test_confirmed_android_contact_edit_keeps_identity_and_other_fields(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        first = {**contact(), "emails": ["one@example.test", "two@example.test"]}
        body = payload([first])
        self.assertEqual(200, self.commit_contacts(body, self.review("contacts", body).json["review"]).status_code)
        item, = store.contacts("owner")
        key = item["contact_id"]
        store.patch_fields(key, {"company": "Unrelated company", "nickname": "Local nickname"}, "owner")
        prior = store.get(key, "owner")
        changed = payload([{**first, "name": "New synthetic name", "birthday": ""}])
        before = store.contacts_path.read_bytes()
        vcard_prior = store.vcard(key, "owner")
        review = self._contact_edit(changed)
        self.assertEqual(200, review.status_code)
        self.assertEqual(["birthday", "name"], review.json["fields"])
        self.assertFalse(review.headers.getlist("Set-Cookie"))
        self.assertEqual("private, no-store", review.headers["Cache-Control"])
        self.assertNotIn("New synthetic name", review.get_data(as_text=True))
        self.assertEqual(before, store.contacts_path.read_bytes())
        wrong_purpose = self.review("contacts", changed).json["review"]
        self.assertEqual(409, self._contact_edit(changed, wrong_purpose).status_code)
        self.assertEqual(409, self.commit_contacts(changed, review.json["review"]).status_code)
        self.assertEqual(403, self._contact_edit(changed, review.json["review"], headers=APK).status_code)
        self.assertEqual(before, store.contacts_path.read_bytes())
        result = self._contact_edit(changed, review.json["review"])
        self.assertEqual({"updated": 1, "fields": ["birthday", "name"]}, result.json)
        item, = store.contacts("owner")
        self.assertEqual(key, item["contact_id"])
        self.assertEqual({k: v for k, v in prior["fields"].items() if k != "birthday"}
                         | {"display_name": "New synthetic name"}, item["fields"])
        self.assertEqual(prior["source"]["source_id"], item["source"]["source_id"])
        self.assertNotEqual(prior["source"]["baseline_v1"]["birthday"], item["source"]["baseline_v1"]["birthday"])
        self.assertIn("BDAY:--0229", vcard_prior)
        self.assertNotIn("BDAY:", store.vcard(key, "owner"))
        self.assertIn("TEL:555-2345", store.vcard(key, "owner"))
        self.assertEqual("in-sync", self._compare("contacts", changed).json["rows"][0]["state"])
        persisted = store.contacts_path.read_bytes()
        self.assertEqual(409, self._contact_edit(changed, review.json["review"]).status_code)
        self.assertEqual(persisted, store.contacts_path.read_bytes())

    def test_contact_edit_checks_rights_exact_batch_and_target_again(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        body = payload([contact()])
        self.assertEqual(200, self.commit_contacts(body, self.review("contacts", body).json["review"]).status_code)
        item, = store.contacts("owner")
        key = item["contact_id"]
        proposed = payload([{**contact(), "birthday": "--08-09"}])
        review = self._contact_edit(proposed)
        self.assertEqual(200, review.status_code)
        token = review.json["review"]
        self.assertEqual(404, self._contact_edit(proposed, token, origin="http://127.0.0.1:9000").status_code)
        self.assertEqual(409, self._contact_edit({**proposed, "enrollment": "d" * 64}, token).status_code)
        self.assertEqual(409, self._contact_edit(payload([{**contact(), "birthday": "--08-10"}]), token).status_code)
        self.assertEqual(409, self._contact_edit(payload([{**contact(), "phones": ["555-1230"]}])).status_code)
        self.assertEqual(422, self._contact_edit(payload([contact(), contact("source:2")])).status_code)
        store.patch_fields(key, {"nickname": "Edited during review"}, "owner")
        before = store.contacts_path.read_bytes()
        self.assertEqual(409, self._contact_edit(proposed, token).status_code)
        self.assertEqual(before, store.contacts_path.read_bytes())
        token = self._contact_edit(proposed).json["review"]
        store.patch_fields(key, {"birthday": "--10-11"}, "owner")
        before = store.contacts_path.read_bytes()
        self.assertEqual(409, self._contact_edit(proposed, token).status_code)
        self.assertEqual(409, self._contact_edit(proposed).status_code)
        self.assertEqual(before, store.contacts_path.read_bytes())

        fresh = payload([{**contact(), "birthday": "--10-11", "name": "Changed on Android"}])
        token = self._contact_edit(fresh).json["review"]
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET is_admin=0 WHERE id=?", (self._account_id(),))
            db.execute("INSERT INTO user_permission(user_id, feature, enabled, updated_at) VALUES (?, 'contacts', 0, 'test')",
                       (self._account_id(),))
            db.commit()
        self.assertEqual(403, self._contact_edit(fresh, token).status_code)
        self.assertEqual(before, store.contacts_path.read_bytes())

    def _birthday_export(self, step, document, *, headers=None):
        return self.mobile.post(PAGE + "contact-birthday-export/" + step, base_url=ORIGIN, json=document,
                                headers=self.headers if headers is None else headers)

    def test_device_local_birthday_roundtrip_requires_readback_and_preserves_same_name_contact(self):
        from app.android_sync_contact_export import LOCAL_CONTACT_SCOPE
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        first = contact("17")
        body = {**payload([first]), "android_scope": LOCAL_CONTACT_SCOPE}
        self.assertEqual(200, self.commit_contacts(body, self.review("contacts", body).json["review"]).status_code)
        item, = store.contacts("owner")
        key = item["contact_id"]
        same_name = {**body, "rows": [{**contact("18"), "birthday": "--03-10"}]}
        self.assertEqual(200, self.commit_contacts(
            same_name, self.review("contacts", same_name).json["review"]).status_code)
        other, = (row for row in store.contacts("owner") if row["contact_id"] != key)
        old_baseline = item["source"]["baseline_v1"]
        detail_url = f"/documents/contacts/{key}"
        form = {"contact_id": key, "display_name": "Same Name", "phone": "555-1234",
                "custom_vcard_000_tel": "TEL:555-2345", "birthday": "--08-09"}
        saved = self.client.post("/documents/contacts", data=form,
                                 headers=self._csrf_headers(self.client, detail_url))
        self.assertEqual((302, detail_url), (saved.status_code, saved.location))
        saved_contact = store.get(key, "owner")
        self.assertEqual({**item["fields"], "birthday": "--08-09"}, saved_contact["fields"])
        self.assertEqual(item["source"], saved_contact["source"])
        self.assertEqual("export", self._compare("contacts", body).json["rows"][0]["state"])
        expected_present = {**first, "birthday": "--08-09"}
        before = store.contacts_path.read_bytes()
        denied = self._birthday_export("review", body, headers=APK)
        self.assertEqual(403, denied.status_code)
        foreign = self._birthday_export("review", {**body, "android_scope": "external-account"})
        self.assertEqual(403, foreign.status_code)
        preview = self._birthday_export("review", body)
        self.assertEqual(200, preview.status_code)
        self.assertEqual("private, no-store", preview.headers["Cache-Control"])
        self.assertFalse(preview.headers.getlist("Set-Cookie"))
        self.assertEqual("--08-09", preview.json["birthday"])
        self.assertNotIn(first["phones"][0], preview.get_data(as_text=True))
        auth = {"batch": body, "review": preview.json["review"]}
        self.assertEqual({"birthday": "--08-09"}, self._birthday_export("authorize", auth).json)
        self.assertEqual(409, self.commit_contacts(body, auth["review"]).status_code)
        self.assertEqual(409, self._birthday_export("acknowledge", {**auth, "observed": first}).status_code)
        self.assertEqual(409, self._birthday_export("acknowledge",
                                      {**auth, "observed": {**expected_present, "name": "Unexpected change"}}).status_code)
        self.assertEqual(before, store.contacts_path.read_bytes())
        self.assertEqual({"acknowledged": 1}, self._birthday_export("acknowledge",
                                                                {**auth, "observed": expected_present}).json)
        current = store.get(key, "owner")
        self.assertEqual("--08-09", current["fields"]["birthday"])
        self.assertNotEqual(old_baseline["birthday"], current["source"]["baseline_v1"]["birthday"])
        self.assertEqual(old_baseline["name"], current["source"]["baseline_v1"]["name"])
        next_device = {**body, "rows": [{**first, "birthday": "--02-29"}]}
        self.assertEqual("import", self._compare("contacts", next_device).json["rows"][0]["state"])
        before = store.contacts_path.read_bytes()
        self.assertEqual(409, self._birthday_export("acknowledge", {**auth, "observed": expected_present}).status_code)
        self.assertEqual(before, store.contacts_path.read_bytes())

        return_review = self._contact_edit(next_device)
        self.assertEqual(200, return_review.status_code)
        self.assertEqual(["birthday"], return_review.json["fields"])
        self.assertEqual(before, store.contacts_path.read_bytes())
        return_token = return_review.json["review"]
        self.assertEqual({"updated": 1, "fields": ["birthday"]},
                         self._contact_edit(next_device, return_token).json)
        landed = store.get(key, "owner")
        self.assertEqual(current["source"]["source_id"], landed["source"]["source_id"])
        self.assertEqual({**current["fields"], "birthday": "--02-29"}, landed["fields"])
        self.assertIn("BDAY:--0229", store.vcard(key, "owner"))
        self.assertEqual(other, store.get(other["contact_id"], "owner"))
        self.assertEqual(2, len(store.contacts("owner")))
        self.assertEqual("in-sync", self._compare("contacts", next_device).json["rows"][0]["state"])
        persisted = store.contacts_path.read_bytes()
        self.assertEqual(409, self._contact_edit(next_device, return_token).status_code)
        self.assertEqual(persisted, store.contacts_path.read_bytes())

    def _birthday_conflict(self, direction, step, document, *, headers=None):
        return self.mobile.post(PAGE + "contact-birthday-conflict-" + direction + "/" + step,
                                base_url=ORIGIN, json=document, headers=self.headers if headers is None else headers)

    def _conflicting_local_birthday(self):
        from app.android_sync_contact_export import LOCAL_CONTACT_SCOPE
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        first = contact("17")
        body = {**payload([first]), "android_scope": LOCAL_CONTACT_SCOPE}
        self.assertEqual(200, self.commit_contacts(body, self.review("contacts", body).json["review"]).status_code)
        item, = store.contacts("owner")
        key = item["contact_id"]
        store.patch_fields(key, {"birthday": "--08-09"}, "owner")
        return store, key, {**body, "rows": [{**first, "birthday": "2000-02-29"}]}

    def test_birthday_conflict_explicit_android_choice_preserves_contact_and_invalidates_old_review(self):
        store, key, body = self._conflicting_local_birthday()
        self.assertEqual(409, self._contact_edit(body).status_code)
        self.assertEqual(409, self._birthday_export("review", body).status_code)
        compare = self._compare("contacts", body).json["rows"][0]
        self.assertEqual([{"field": "birthday", "android": "2000-02-29", "office": "--08-09"}], compare["conflicts"])
        self.assertEqual(403, self._birthday_conflict("import", "review", body, headers=APK).status_code)
        preview = self._birthday_conflict("import", "review", body)
        self.assertEqual(200, preview.status_code)
        self.assertEqual("--08-09", preview.json["birthday"])
        self.assertEqual("private, no-store", preview.headers["Cache-Control"])
        self.assertEqual(["birthday"], preview.json["fields"])
        save = {"review": preview.json["review"], "batch": body}
        before = store.get(key, "owner")
        self.assertEqual(409, self._birthday_conflict("export", "authorize", save).status_code)
        store.patch_fields(key, {"birthday": "--08-10"}, "owner")
        self.assertEqual(409, self._birthday_conflict("import", "commit", save).status_code)
        self.assertEqual("--08-10", store.get(key, "owner")["fields"]["birthday"])
        preview = self._birthday_conflict("import", "review", body)
        save["review"] = preview.json["review"]
        self.assertEqual({"updated": 1, "fields": ["birthday"]},
                         self._birthday_conflict("import", "commit", save).json)
        self.assertEqual({**before["fields"], "birthday": "2000-02-29"}, store.get(key, "owner")["fields"])
        self.assertEqual("in-sync", self._compare("contacts", body).json["rows"][0]["state"])
        self.assertEqual(409, self._birthday_conflict("import", "commit", save).status_code)

    def test_birthday_conflict_explicit_office_choice_requires_exact_readback(self):
        store, key, body = self._conflicting_local_birthday()
        bad = {**body, "rows": [{**body["rows"][0], "name": "Separate unreviewed name"}]}
        for direction in ("import", "export"):
            self.assertEqual(409, self._birthday_conflict(direction, "review", bad).status_code)
        preview = self._birthday_conflict("export", "review", body)
        self.assertEqual(200, preview.status_code)
        save = {"review": preview.json["review"], "batch": body}
        self.assertEqual(409, self._birthday_export("authorize", save).status_code)
        self.assertEqual(409, self._birthday_conflict("import", "commit", save).status_code)
        self.assertEqual({"birthday": "--08-09"}, self._birthday_conflict("export", "authorize", save).json)
        before = store.get(key, "owner")
        observed = {**body["rows"][0], "birthday": "--08-09"}
        self.assertEqual(409, self._birthday_conflict("export", "acknowledge",
                              {**save, "observed": {**observed, "emails": ["synthetic@example.test"]}}).status_code)
        self.assertEqual(before, store.get(key, "owner"))
        self.assertEqual({"acknowledged": 1}, self._birthday_conflict("export", "acknowledge",
                                                                   {**save, "observed": observed}).json)
        self.assertEqual(before["fields"], store.get(key, "owner")["fields"])
        self.assertEqual("in-sync", self._compare("contacts", {**body, "rows": [observed]}).json["rows"][0]["state"])

    def test_birthday_export_rejects_stale_target_and_no_implicit_add_clear_or_conflict(self):
        from app.android_sync_contact_export import LOCAL_CONTACT_SCOPE
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        first = contact("17")
        body = {**payload([first]), "android_scope": LOCAL_CONTACT_SCOPE}
        self.assertEqual(200, self.commit_contacts(body, self.review("contacts", body).json["review"]).status_code)
        item, = store.contacts("owner")
        key = item["contact_id"]
        store.patch_fields(key, {"birthday": ""}, "owner")
        self.assertEqual(409, self._birthday_export("review", body).status_code)
        store.patch_fields(key, {"birthday": "2000-09-10"}, "owner")
        preview = self._birthday_export("review", body)
        self.assertEqual(200, preview.status_code)
        auth = {"batch": body, "review": preview.json["review"]}
        stale = {**body, "rows": [{**first, "birthday": "--08-12"}]}
        self.assertEqual(409, self._birthday_export("review", stale).status_code)
        store.patch_fields(key, {"nickname": "New SimpleOffice field"}, "owner")
        before = store.contacts_path.read_bytes()
        self.assertEqual(409, self._birthday_export("authorize", auth).status_code)
        self.assertEqual(409, self._birthday_export("acknowledge",
                              {**auth, "observed": {**first, "birthday": "2000-09-10"}}).status_code)
        self.assertEqual(before, store.contacts_path.read_bytes())

    def _common(self, source, body, token=None, *, headers=None):
        step = "review" if token is None else "commit"
        return self.mobile.post(PAGE + source + "-common/" + step, base_url=ORIGIN,
                                headers=self.headers if headers is None else headers,
                                json=body if token is None else {"batch": body, "review": token})

    def test_interrupted_contact_receipt_can_confirm_equal_state_without_field_write(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        first = contact()
        body = payload([first])
        self.assertEqual(200, self.commit_contacts(body, self.review("contacts", body).json["review"]).status_code)
        item, = store.contacts("owner")
        store.patch_fields(item["contact_id"], {"birthday": "--08-09"}, "owner")
        latest = {**first, "birthday": "--08-09"}
        same = payload([latest])
        before_item, = store.contacts("owner")
        before = store.contacts_path.read_bytes()
        self.assertEqual("confirm-common", self._compare("contacts", same).json["rows"][0]["state"])
        self.assertEqual(403, self._common("contact", same, headers=APK).status_code)
        token = self._common("contact", same).json["review"]
        self.assertEqual(before, store.contacts_path.read_bytes())
        self.assertEqual(409, self._common("contact", body, token).status_code)
        self.assertEqual(409, self.commit_contacts(same, token).status_code)
        self.assertEqual({"acknowledged": 1}, self._common("contact", same, token).json)
        after, = store.contacts("owner")
        self.assertEqual({k: v for k, v in before_item.items() if k != "source"},
                         {k: v for k, v in after.items() if k != "source"})
        self.assertEqual("in-sync", self._compare("contacts", same).json["rows"][0]["state"])
        follow = payload([{**latest, "birthday": "--08-10"}])
        self.assertEqual("import", self._compare("contacts", follow).json["rows"][0]["state"])
        self.assertEqual(409, self._common("contact", same, token).status_code)

    def test_interrupted_appointment_receipt_cannot_confirm_actual_conflict_or_publish_dav(self):
        collections, _, report, _, _ = self._dav_import_fixture()
        first = event()
        body = payload([first], office="own-phone")
        self.assertEqual(200, self.commit_calendar(body, self.review("calendar", body).json["review"]).status_code)
        item, = collections.events.events("owner", "own-phone")

        def rename(title):
            collections.events.update(item["event_id"], title, item["reason"], item["start"], item["end"], "",
                                      "owner", "private", "", [], "own-phone")

        rename("Edited in Office")
        same = payload([event(title="Edited in Office")], office="own-phone")
        self.assertEqual("confirm-common", self._compare("calendar", same).json["rows"][0]["state"])
        token = self._common("calendar", same).json["review"]
        rename("Changed again")
        self.assertEqual("review", self._compare("calendar", same).json["rows"][0]["state"])
        self.assertEqual(409, self._common("calendar", same, token).status_code)
        self.assertEqual(409, self._common("calendar", same).status_code)
        aligned = payload([event(title="Changed again")], office="own-phone")
        token = self._common("calendar", aligned).json["review"]
        _, dav = report()
        before, = collections.events.events("owner", "own-phone")
        self.assertEqual({"acknowledged": 1}, self._common("calendar", aligned, token).json)
        after, = collections.events.events("owner", "own-phone")
        self.assertEqual({k: v for k, v in before.items() if k != "source"},
                         {k: v for k, v in after.items() if k != "source"})
        self.assertEqual(([], dav), report(dav))
        self.assertEqual("in-sync", self._compare("calendar", aligned).json["rows"][0]["state"])

    def test_calendar_compare_detects_simpleoffice_edit_and_defers_ambiguous_time(self):
        from app.document_store import atomic_json_write
        collections = CalendarCollections(app.config["DOCUMENT_ROOT"])
        collections.create("Handy-Kalender", "owner", calendar_id="own-phone")
        timed = event(title="Timed", start="2026-10-24T09:00:00Z", end="2026-10-24T10:00:00Z",
                      timezone="Europe/Berlin", all_day=False)
        body = payload([timed], office="own-phone")
        approval = self.review("calendar", body).json["review"]
        self.assertEqual(200, self.commit_calendar(body, approval).status_code)
        self.assertEqual("in-sync", self._compare("calendar", body).json["rows"][0]["state"])
        raw = collections.events._read()
        raw["events"][0]["title"] = "Edited in SimpleOffice"
        atomic_json_write(collections.events.path, raw)
        row, = self._compare("calendar", body).json["rows"]
        self.assertEqual("export", row["state"])
        self.assertEqual(["title"], row["to_android"])
        raw["events"][0].update(start="2026-10-25T02:30:00", end="2026-10-25T03:30:00")
        atomic_json_write(collections.events.path, raw)
        before = collections.events.path.read_bytes()
        row, = self._compare("calendar", body).json["rows"]
        self.assertEqual({"id": timed["id"], "state": "unavailable"}, row)
        self.assertEqual(before, collections.events.path.read_bytes())

    def test_calendar_commit_creates_once_preserves_dates_and_does_not_overwrite(self):
        collections = CalendarCollections(app.config["DOCUMENT_ROOT"])
        store = collections.events
        collections.create("Handy-Kalender", "owner", calendar_id="own-phone")
        body = payload([event()], office="own-phone")
        token = self.review("calendar", body).json["review"]
        self.assertEqual(403, self.commit_calendar(body, token, headers=APK).status_code)
        self.assertEqual([], store.events("owner"))
        confirmed = self.commit_calendar(body, token)
        self.assertEqual(200, confirmed.status_code)
        self.assertEqual({"created": 1, "unchanged": 0}, confirmed.json)
        item, = store.events("owner", "own-phone")
        self.assertEqual(("2026-03-29", "2026-03-30"), (item["start"], item["end"]))
        self.assertEqual("private", item["visibility"])
        self.assertEqual([], store.events("foreign", "own-phone"))
        from app.android_managed_snapshot import calendar_rows
        self.assertEqual([], calendar_rows(app.config["DOCUMENT_ROOT"], "owner", ["own-phone"], False))
        data = store.path.read_bytes()
        self.assertEqual(409, self.commit_calendar(body, token).status_code)
        self.assertEqual(data, store.path.read_bytes())
        changed = payload([event(title="Updated elsewhere")], office="own-phone")
        retry = self.commit_calendar(changed, self.review("calendar", changed).json["review"])
        self.assertEqual({"created": 0, "unchanged": 1}, retry.json)
        self.assertEqual(data, store.path.read_bytes())
        self.assertEqual(409, self.review("calendar", {**body, "office_scope": "default"}).status_code)

    def _dav_import_fixture(self):
        import base64

        collections = CalendarCollections(app.config["DOCUMENT_ROOT"])
        collections.create("Handy-Kalender", "owner", calendar_id="own-phone")
        password = "synthetic-dav-test-password"
        collections.activate("owner", password, "owner")
        auth = base64.b64encode(f"owner:{password}".encode()).decode("ascii")
        client = app.test_client()
        path = "/caldav/calendars/owner/own-phone/"

        def report(token=""):
            from xml.etree import ElementTree

            response = client.open(path, method="REPORT", headers={"Authorization": f"Basic {auth}"},
                                   data=f'<d:sync-collection xmlns:d="DAV:"><d:sync-token>{token}</d:sync-token>'
                                        '<d:sync-level>1</d:sync-level><d:prop><d:getetag/></d:prop></d:sync-collection>')
            self.assertEqual(207, response.status_code)
            parsed = ElementTree.fromstring(response.data)
            return ([item.text for item in parsed.findall("{DAV:}response/{DAV:}href")],
                    parsed.findtext("{DAV:}sync-token"))

        return collections, path, report, client, {"Authorization": f"Basic {auth}"}

    def _calendar_edit(self, body, token=None, *, headers=None):
        route = "calendar-update-review" if token is None else "calendar-update-commit"
        return self.mobile.post(PAGE + route, base_url=ORIGIN, headers=self.headers if headers is None else headers,
                                json=body if token is None else {"batch": body, "review": token})

    def _calendar_export(self, step, document, *, headers=None):
        return self.mobile.post(PAGE + "calendar-local-export/" + step, base_url=ORIGIN, json=document,
                                headers=self.headers if headers is None else headers)

    def test_calendar_export_only_advances_baseline_after_exact_local_readback(self):
        collections, _, report, _, _ = self._dav_import_fixture()
        first = event(location="Android room")
        body = payload([first], office="own-phone")
        self.assertEqual(200, self.commit_calendar(body, self.review("calendar", body).json["review"]).status_code)
        item, = collections.events.events("owner", "own-phone")
        calendar_url = "/documents/calendar?month=2026-03"
        saved = self.client.post(f"/documents/calendar/{item['event_id']}",
                                 data={"title": "Office title", "reason": item["reason"], "start": item["start"],
                                       "end": item["end"], "calendar_id": "own-phone", "location": ""},
                                 headers=self._csrf_headers(self.client, calendar_url))
        self.assertEqual((302, "/documents/calendar"), (saved.status_code, saved.location))
        self.assertEqual("export", self._compare("calendar", body).json["rows"][0]["state"])
        current, = collections.events.events("owner", "own-phone")
        _, dav_before = report()
        before = collections.events.path.read_bytes()
        self.assertEqual(403, self._calendar_export("review", body, headers=APK).status_code)
        review = self._calendar_export("review", body)
        self.assertEqual(200, review.status_code)
        self.assertEqual({"title": "Office title", "location": ""}, review.json["changes"])
        self.assertFalse(review.headers.getlist("Set-Cookie"))
        auth = {"batch": body, "review": review.json["review"]}
        self.assertEqual({"changes": review.json["changes"]}, self._calendar_export("authorize", auth).json)
        old_token = self.review("calendar", body).json["review"]
        self.assertEqual(409, self._calendar_export("authorize", {**auth, "review": old_token}).status_code)
        self.assertEqual(409, self.commit_calendar(body, auth["review"]).status_code)
        observed = {**first, "title": "Office title", "location": ""}
        self.assertEqual(409, self._calendar_export("acknowledge", {**auth, "observed": first}).status_code)
        self.assertEqual(409, self._calendar_export("acknowledge",
                                      {**auth, "observed": {**observed, "end": "2026-03-31"}}).status_code)
        self.assertEqual(before, collections.events.path.read_bytes())
        self.assertEqual({"acknowledged": 1}, self._calendar_export("acknowledge", {**auth, "observed": observed}).json)
        after, = collections.events.events("owner", "own-phone")
        self.assertEqual({k: v for k, v in current.items() if k != "source"},
                         {k: v for k, v in after.items() if k != "source"})
        self.assertEqual(([], dav_before), report(dav_before))
        device_later = payload([{**observed, "location": "Different handset room"}], office="own-phone")
        self.assertEqual("import", self._compare("calendar", device_later).json["rows"][0]["state"])
        persisted = collections.events.path.read_bytes()
        self.assertEqual(409, self._calendar_export("acknowledge", {**auth, "observed": observed}).status_code)
        self.assertEqual(persisted, collections.events.path.read_bytes())

    def test_calendar_roundtrip_preserves_dst_zone_identity_and_dav_revision(self):
        collections, path, report, _, _ = self._dav_import_fixture()
        first = event(start="2026-10-25T00:30:00Z", end="2026-10-25T01:30:00Z", all_day=False)
        body = payload([first], office="own-phone")
        self.assertEqual(200, self.commit_calendar(body, self.review("calendar", body).json["review"]).status_code)
        item, = collections.events.events("owner", "own-phone")
        changed = {**first, "start": "2026-10-25T01:30:00Z", "end": "2026-10-25T02:30:00Z"}
        collections.events.update(item["event_id"], item["title"], item["reason"], changed["start"], changed["end"],
                                  "", "owner", "private", "", [], "own-phone")
        review = self._calendar_export("review", body)
        self.assertEqual(200, review.status_code)
        self.assertEqual({"start": changed["start"], "end": changed["end"]}, review.json["changes"])
        auth = {"batch": body, "review": review.json["review"]}
        _, before = report()
        self.assertEqual(409, self._calendar_export("acknowledge",
                              {**auth, "observed": {**changed, "timezone": "UTC"}}).status_code)
        self.assertEqual({"acknowledged": 1}, self._calendar_export("acknowledge", {**auth, "observed": changed}).json)
        self.assertEqual(([], before), report(before))
        row, = collections.events.events("owner", "own-phone")
        self.assertEqual((item["event_id"], "Europe/Berlin"), (row["event_id"], row["timezone"]))
        self.assertEqual("in-sync", self._compare("calendar", payload([changed], office="own-phone")).json["rows"][0]["state"])

        # A later Android edit must be compared to the last confirmed state, not the original import.
        returned = {**changed, "start": "2026-10-25T02:30:00Z", "end": "2026-10-25T03:30:00Z"}
        return_batch = payload([returned], office="own-phone")
        compare = self._compare("calendar", return_batch)
        self.assertEqual("import", compare.json["rows"][0]["state"])
        back = self._calendar_edit(return_batch)
        self.assertEqual(200, back.status_code)
        self.assertEqual(["end", "start"], back.json["fields"])
        self.assertEqual(([], before), report(before))
        self.assertEqual(200, self._calendar_edit(return_batch, back.json["review"]).status_code)
        returned_row, = collections.events.events("owner", "own-phone")
        self.assertEqual((item["event_id"], "Europe/Berlin", returned["start"], returned["end"]),
                         tuple(returned_row[key] for key in ("event_id", "timezone", "start", "end")))
        updated, after = report(before)
        self.assertEqual([f'{path}{item["event_id"]}.ics'], updated)
        self.assertEqual(([], after), report(after))
        self.assertEqual(409, self._calendar_edit(return_batch, back.json["review"]).status_code)
        self.assertEqual(([], after), report(after))
        self.assertEqual("in-sync", self._compare("calendar", return_batch).json["rows"][0]["state"])

    def test_calendar_export_rejects_kind_change_and_stale_appointments(self):
        collections = CalendarCollections(app.config["DOCUMENT_ROOT"])
        collections.create("Handy-Kalender", "owner", calendar_id="own-phone")
        collections.create("Foreign calendar", "foreign", calendar_id="foreign")
        collections.update_sharing("foreign", {"owner": "edit"}, "foreign")
        body = payload([event()], office="own-phone")
        self.assertEqual(200, self.commit_calendar(body, self.review("calendar", body).json["review"]).status_code)
        item, = collections.events.events("owner", "own-phone")
        rev = item["event_id"]

        def update(title, start=item["start"], end=item["end"], reason=item["reason"]):
            collections.events.update(rev, title, reason, start, end, "", "owner", "private", "", [], "own-phone")

        update("New title", "2026-03-30T09:00:00Z", "2026-03-30T10:00:00Z")
        self.assertEqual(409, self._calendar_export("review", body).status_code)
        update("New title")
        self.assertEqual(403, self._calendar_export("review", {**body, "office_scope": "foreign"}).status_code)
        conflict = payload([event(title="New on Android")], office="own-phone")
        self.assertEqual(409, self._calendar_export("review", conflict).status_code)
        review = self._calendar_export("review", body)
        self.assertEqual(200, review.status_code)
        auth = {"batch": body, "review": review.json["review"]}
        update("New title", reason="Non-exported change")
        before = collections.events.path.read_bytes()
        self.assertEqual(409, self._calendar_export("authorize", auth).status_code)
        self.assertEqual(409, self._calendar_export("acknowledge",
                              {**auth, "observed": event(title="New title")}).status_code)
        self.assertEqual(before, collections.events.path.read_bytes())

    def test_calendar_mixed_title_then_time(self):
        collections, _, report, _, _ = self._dav_import_fixture()
        first = event(all_day=False, timezone="UTC", start="2026-03-29T09:00:00Z", end="2026-03-29T10:00:00Z")
        initial = payload([first], office="own-phone")
        self.assertEqual(200, self.commit_calendar(initial, self.review("calendar", initial).json["review"]).status_code)
        item, = collections.events.events("owner", "own-phone")
        start, end = "2026-03-29T11:00:00Z", "2026-03-29T12:00:00Z"
        collections.events.update(item["event_id"], item["title"], item["reason"], start, end, "",
                                  "owner", "private", "", [], "own-phone", {"timezone": "UTC"})
        _, dav_before = report()
        changed = {**first, "title": "Phone title"}
        body = payload([changed], office="own-phone")
        self.assertEqual("merge", self._compare("calendar", body).json["rows"][0]["state"])
        before = collections.events.path.read_bytes()
        preview = self._calendar_edit(body)
        self.assertEqual(200, preview.status_code, preview.json)
        self.assertEqual(["title"], preview.json["fields"])
        self.assertEqual(before, collections.events.path.read_bytes())
        self.assertEqual(409, self._calendar_edit(payload([{**changed, "title": "Other title"}], office="own-phone"), preview.json["review"]).status_code)
        self.assertEqual(before, collections.events.path.read_bytes())
        confirmed = self._calendar_edit(body, preview.json["review"])
        self.assertEqual(200, confirmed.status_code, confirmed.json)
        written, = collections.events.events("owner", "own-phone")
        self.assertEqual((item["event_id"], "Phone title", start, end),
                         tuple(written[k] for k in ("event_id", "title", "start", "end")))
        urls, dav_after = report(dav_before)
        self.assertEqual(1, len(urls))
        self.assertEqual("export", self._compare("calendar", body).json["rows"][0]["state"])
        review = self._calendar_export("review", body)
        self.assertEqual(200, review.status_code, review.json)
        self.assertEqual({"start": start, "end": end}, review.json["changes"])
        auth = {"batch": body, "review": review.json["review"]}
        self.assertEqual(200, self._calendar_export("authorize", auth).status_code)
        self.assertEqual(409, self._calendar_export("acknowledge", {**auth, "observed": changed}).status_code)
        observed = {**changed, "start": start, "end": end}
        self.assertEqual(200, self._calendar_export("acknowledge", {**auth, "observed": observed}).status_code)
        self.assertEqual("in-sync", self._compare("calendar", payload([observed], office="own-phone")).json["rows"][0]["state"])
        self.assertEqual(([], dav_after), report(dav_after))

    def test_calendar_single_edit_preserves_date_and_publishes_one_caldav_change(self):
        collections, path, report, client, auth = self._dav_import_fixture()
        first = payload([event(location="Old room")], office="own-phone")
        self.assertEqual(200, self.commit_calendar(first, self.review("calendar", first).json["review"]).status_code)
        item, = collections.events.events("owner", "own-phone")
        before_ics = client.get(f'{path}{item["event_id"]}.ics', headers=auth)
        self.assertIn(b"DTSTART;VALUE=DATE:20260329", before_ics.data)
        self.assertIn(b"DTEND;VALUE=DATE:20260330", before_ics.data)
        self.assertIn(b"LOCATION:Old room", before_ics.data)
        _, before_token = report()
        changed = payload([event(start="2026-03-30", end="2026-03-31", location="")], office="own-phone")
        original = collections.events.path.read_bytes()
        preview = self._calendar_edit(changed)
        self.assertEqual(200, preview.status_code)
        self.assertEqual(["end", "location", "start"], preview.json["fields"])
        self.assertFalse(preview.headers.getlist("Set-Cookie"))
        self.assertEqual(original, collections.events.path.read_bytes())
        self.assertEqual(403, self._calendar_edit(changed, preview.json["review"], headers=APK).status_code)
        wrong_token = self.review("calendar", changed).json["review"]
        self.assertEqual(409, self._calendar_edit(changed, wrong_token).status_code)
        self.assertEqual(409, self.commit_calendar(changed, preview.json["review"]).status_code)
        self.assertEqual(original, collections.events.path.read_bytes())
        confirmed = self._calendar_edit(changed, preview.json["review"])
        self.assertEqual({"updated": 1, "fields": ["end", "location", "start"]}, confirmed.json)
        written, = collections.events.events("owner", "own-phone")
        for field in ("event_id", "title", "reason", "calendar_id", "owner", "created_at"):
            self.assertEqual(item[field], written[field])
        self.assertEqual(("2026-03-30", "2026-03-31", "", "UTC"),
                         tuple(written[field] for field in ("start", "end", "location", "timezone")))
        self.assertEqual(item["source"]["source_id"], written["source"]["source_id"])
        self.assertEqual("in-sync", self._compare("calendar", changed).json["rows"][0]["state"])
        urls, after_token = report(before_token)
        self.assertEqual([f'{path}{item["event_id"]}.ics'], urls)
        self.assertEqual(([], after_token), report(after_token))
        ics = client.get(urls[0], headers=auth)
        self.assertNotEqual(before_ics.headers["ETag"], ics.headers["ETag"])
        self.assertIn(b"DTSTART;VALUE=DATE:20260330", ics.data)
        self.assertIn(b"DTEND;VALUE=DATE:20260331", ics.data)
        self.assertNotIn(b"LOCATION:", ics.data)
        self.assertEqual(409, self._calendar_edit(changed, preview.json["review"]).status_code)
        self.assertEqual(([], after_token), report(after_token))

    def test_calendar_update_recovers_the_single_dav_publication_after_interruption(self):
        from unittest.mock import patch

        collections, path, report, client, auth = self._dav_import_fixture()
        first = payload([event(start="2026-10-25T00:30:00Z", end="2026-10-25T01:30:00Z",
                               all_day=False)], office="own-phone")
        self.assertEqual(200, self.commit_calendar(first, self.review("calendar", first).json["review"]).status_code)
        item, = collections.events.events("owner", "own-phone")
        _, before = report()
        changed = payload([event(start="2026-10-25T01:30:00Z", end="2026-10-25T02:30:00Z",
                                 all_day=False)], office="own-phone")
        token = self._calendar_edit(changed).json["review"]
        with patch.object(CalendarCollections, "_append_sync_changes_locked", side_effect=OSError("test journal failure")):
            self.assertEqual(503, self._calendar_edit(changed, token).status_code)
        stored, = collections.events.events("owner", "own-phone")
        self.assertEqual(item["event_id"], stored["event_id"])
        self.assertEqual("2026-10-25T01:30:00Z", stored["start"])
        self.assertIn("android_dav_pending", collections.events._read())
        expected_path = f'{path}{item["event_id"]}.ics'
        resources, after = report(before)
        self.assertEqual([expected_path], resources)
        self.assertEqual(([], after), report(after))
        ics = client.get(expected_path, headers=auth)
        self.assertIn(b"DTSTART:20261025T013000Z", ics.data)
        self.assertIn(b"DTEND:20261025T023000Z", ics.data)
        self.assertNotIn("android_dav_pending", collections.events._read())
        self.assertEqual(409, self._calendar_edit(changed, token).status_code)
        self.assertEqual(([], after), report(after))

    def test_calendar_edit_fails_closed_for_other_destination_and_changed_target(self):
        collections = CalendarCollections(app.config["DOCUMENT_ROOT"])
        collections.create("Handy-Kalender", "owner", calendar_id="own-phone")
        collections.create("Foreign calendar", "foreign", calendar_id="foreign")
        collections.update_sharing("foreign", {"owner": "edit"}, "foreign")
        first = payload([event()], office="own-phone")
        self.assertEqual(200, self.commit_calendar(first, self.review("calendar", first).json["review"]).status_code)
        proposed = payload([event(title="New on Android")], office="own-phone")
        review = self._calendar_edit(proposed)
        self.assertEqual(200, review.status_code)
        token = review.json["review"]
        self.assertEqual(403, self._calendar_edit({**proposed, "office_scope": "foreign"}, token).status_code)
        self.assertEqual(409, self._calendar_edit({**proposed, "office_scope": "default"}, token).status_code)
        self.assertEqual(409, self._calendar_edit(payload([event(title="Unreviewed")], office="own-phone"), token).status_code)
        item, = collections.events.events("owner", "own-phone")
        collections.events.update(item["event_id"], item["title"], "New local reason", item["start"], item["end"],
                                  "", "owner", "private", "", [], "own-phone")
        prior = collections.events.path.read_bytes()
        self.assertEqual(409, self._calendar_edit(proposed, token).status_code)
        self.assertEqual(prior, collections.events.path.read_bytes())
        token = self._calendar_edit(proposed).json["review"]
        collections.events.set_participants(item["event_id"], [{"email": "fixture@example.test"}], "owner")
        prior = collections.events.path.read_bytes()
        self.assertEqual(409, self._calendar_edit(proposed, token).status_code)
        self.assertEqual(409, self._calendar_edit(proposed).status_code)
        self.assertEqual(prior, collections.events.path.read_bytes())

    def test_prior_caldav_token_receives_two_imported_events_exactly_once(self):
        collections, path, report, client, auth = self._dav_import_fixture()
        empty, before = report()
        self.assertEqual([], empty)
        body = payload([event(id="event:1"), event(id="event:2", title="Second fixture")], office="own-phone")
        preview = self.review("calendar", body)
        self.assertEqual((0, 2), (preview.json["linked"], preview.json["new"]))
        self.assertEqual(([], before), report(before))
        confirmed = self.commit_calendar(body, preview.json["review"])
        self.assertEqual({"created": 2, "unchanged": 0}, confirmed.json)
        resources, after = report(before)
        self.assertNotEqual(before, after)
        entries = collections.events.events("owner", "own-phone")
        self.assertEqual({f'{path}{row["event_id"]}.ics' for row in entries}, set(resources))
        self.assertEqual(2, len(resources))
        for resource in resources:
            self.assertEqual(200, client.get(resource, headers=auth).status_code)
        repeat = self.review("calendar", body)
        self.assertEqual({"created": 0, "unchanged": 2}, self.commit_calendar(body, repeat.json["review"]).json)
        self.assertEqual(([], after), report(after))
        self.assertEqual(2, len(collections.events.events("owner", "own-phone")))

    def test_caldav_edit_keeps_the_same_android_link_and_review_baseline(self):
        collections, path, _, client, auth = self._dav_import_fixture()
        body = payload([event()], office="own-phone")
        approval = self.review("calendar", body).json["review"]
        self.assertEqual(200, self.commit_calendar(body, approval).status_code)
        before, = collections.events.events("owner", "own-phone")
        resource = f'{path}{before["event_id"]}.ics'
        read = client.get(resource, headers=auth)
        self.assertEqual(200, read.status_code)
        encoded = read.data.replace(b"SUMMARY:Synthetic", b"SUMMARY:Edited in DAV")
        self.assertNotEqual(read.data, encoded)
        update = client.put(resource, headers={**auth, "If-Match": read.headers["ETag"]},
                            data=encoded, content_type="text/calendar")
        self.assertEqual(204, update.status_code)
        after, = collections.events.events("owner", "own-phone")
        self.assertEqual(before["event_id"], after["event_id"])
        self.assertEqual("Edited in DAV", after["title"])
        self.assertEqual(before["source"], after["source"])
        self.assertEqual(6, len(after["source"]["baseline_v1"]))
        self.assertNotIn("Synthetic", str(after["source"]))
        self.assertEqual(1, self.review("calendar", body).json["linked"])

    def test_caldav_recovers_a_partial_disk_write_without_duplicate_journal_revisions(self):
        from unittest.mock import patch

        from app.calendar_collections import ANDROID_DAV_PENDING
        from app.document_store import atomic_json_write

        for fail_at in ("metadata", "cleanup"):
            with self.subTest(fail_at=fail_at):
                # Isolate each storage-failure scenario in a distinct owned collection.
                collections = CalendarCollections(app.config["DOCUMENT_ROOT"])
                name = f"recover-{fail_at}"
                collections.create(name, "owner", calendar_id=name)
                _, before = collections.sync_changes(name, "owner")
                body = payload([event(id=fail_at)], office=name)
                review = self.review("calendar", body)
                def interrupted(path, data):
                    target = collections.path if fail_at == "metadata" else collections.events.path
                    if path == target:
                        raise OSError("synthetic disk failure")
                    return atomic_json_write(path, data)

                with patch("app.calendar_collections.atomic_json_write", side_effect=interrupted):
                    self.assertEqual(503, self.commit_calendar(body, review.json["review"]).status_code)
                raw = collections.events._read()
                self.assertIn(ANDROID_DAV_PENDING, raw)
                entry, = collections.events.events("owner", name)
                changes, after = collections.sync_changes(name, "owner", before)
                self.assertEqual([f'{entry["event_id"]}.ics'], [change["resource"] for change in changes])
                self.assertEqual(1, changes[0]["revision"])
                self.assertNotIn(ANDROID_DAV_PENDING, collections.events._read())
                self.assertEqual(([], after), collections.sync_changes(name, "owner", after))
                fresh = self.review("calendar", body)
                self.assertEqual({"created": 0, "unchanged": 1}, self.commit_calendar(body, fresh.json["review"]).json)
                self.assertEqual(([], after), collections.sync_changes(name, "owner", after))

    def test_parallel_confirmations_can_commit_only_once(self):
        root = app.config["DOCUMENT_ROOT"]
        actor = "owner"
        principal, session = "b" * 64, "c" * 64
        secret = b"synthetic-ordering-key"
        pending = prepare_batch("calendar", payload([event()], office="default"))
        _, _, revision = inspect_target(root, actor, principal, pending)
        review = issue_review(secret, pending, actor=principal, session=session,
                              target_revision=revision, now=int(time.time()))
        ready = Barrier(2)

        def apply():
            ready.wait(timeout=5)
            try:
                return apply_new_calendar_events(root, actor, principal, session, secret, pending, review)
            except StaleReview:
                return "stale"

        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(lambda _unused: apply(), (1, 2)))
        self.assertCountEqual([1, "stale"], result)
        self.assertEqual(1, len(CalendarCollections(root).events.events(actor)))

    def test_calendar_commit_rejects_replaced_batch_and_changed_destination(self):
        c = CalendarCollections(app.config["DOCUMENT_ROOT"])
        c.create("Initial", "owner", calendar_id="own-phone")
        body = payload([event()], office="own-phone")
        signed = self.review("calendar", body).json["review"]
        foreign_value = payload([event(title="Different payload")], office="own-phone")
        self.assertEqual(409, self.commit_calendar(foreign_value, signed).status_code)
        c.update("own-phone", "owner", name="Renamed")
        self.assertEqual(409, self.commit_calendar(body, signed).status_code)
        self.assertEqual([], c.events.events("owner"))

    def test_review_token_binds_actual_source_actor_session_and_destination(self):
        device = payload([event()], office="default")
        current = prepare_batch("calendar", device)
        new_target = prepare_batch("calendar", {**device, "office_scope": "new-calendar"})
        new_source = prepare_batch("calendar", {**device, "rows": [event(title="Later")]})
        base = dict(actor="alice", session="b" * 64, target_revision="c" * 64, now=1700000000)
        key = b"synthetic-signing"
        signed = issue_review(key, current, **base)
        confirm_review(key, current, signed, **base)
        for batch, changed in ((new_target, {}), (new_source, {}), (current, {"actor": "bob"}),
                               (current, {"session": "d" * 64}), (current, {"target_revision": "e" * 64}),
                               (current, {"now": base["now"] + 300})):
            with self.assertRaises(StaleReview):
                confirm_review(key, batch, signed, **{**base, **changed})

    def test_independent_edits_merge_and_conflicts_defer_the_entire_record(self):
        original = {"birthday": None, "name": "Ada"}
        result = reconcile(baseline=original, android={**original, "name": "Ada A"},
                           office={**original, "birthday": "--02-29"})
        self.assertEqual(Decision.MERGE, result.decision)
        self.assertEqual((("name", "Ada A"),), result.to_office)
        self.assertEqual((("birthday", "--02-29"),), result.to_android)
        conflict = reconcile(baseline=original, android={**original, "name": "Ada A"},
                             office={"name": "Ada B", "birthday": "--02-29"})
        self.assertEqual(Decision.REVIEW, conflict.decision)
        self.assertEqual((), conflict.to_android)
        self.assertEqual(Decision.UNAVAILABLE, reconcile(baseline=original, android=None, office=original).decision)
