"""Synthetic Android batch accounting through the actual authenticated HTTP import routes."""
from app import app
from app.android_managed_snapshot import principal_id
from app.android_sync_review import prepare_batch
from app.android_sync_targets import PROVIDER, source_key
from app.contact_store import ContactStore
from app.db import get_db
from tests.http_api_fixture import CsrfMetadata
from tests.test_android_sync_preview_http import AndroidImportReviewHttpFixture, APK, ORIGIN, PAGE, payload


def row(i):
    return {
        "id": f"source:{i:03d}", "name": "Gleicher Name", "first_name": f"Jörg {i:03d}",
        "last_name": "Müller", "birthday": "--02-29",
        "phones": [f"+49 203 {i:03d}{j}" for j in reversed(range(8))],
        "emails": [f"fixture-{i:03d}-{j}@example.test" for j in reversed(range(8))],
    }


class AndroidContactBulkHttpQaTests(AndroidImportReviewHttpFixture):
    def test_multi_page_retry_overlap_owner_and_rights_revocation(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        rows = [row(i) for i in range(1, 53)]
        first = payload(rows[:25])
        with app.app_context():
            actor = get_db().execute("SELECT id, username FROM user WHERE username='owner'").fetchone()
            owner_id = actor["id"]
            principal = principal_id(dict(actor))
        def identity(item):
            return source_key(prepare_batch("contacts", payload([item])), principal, item["id"])
        # Even a foreign contact with a matching stored source identity must
        # not suppress creation of the current owner's reviewed contact.
        foreign = store.upsert({"display_name": "Gleicher Name", "phone": "555-9999"}, "foreign",
                               source={"provider": PROVIDER, "source_id": identity(rows[0])})
        manual = store.upsert({"display_name": "Gleicher Name", "phone": "555-0000"}, "owner")
        def commit(body, expected_new, expected_linked):
            before = store.contacts_path.read_bytes()
            review = self.review("contacts", body)
            self.assertEqual(200, review.status_code)
            self.assertEqual((expected_new, expected_linked), (review.json["new"], review.json["linked"]))
            self.assertEqual(before, store.contacts_path.read_bytes())
            result = self.commit_contacts(body, review.json["review"])
            self.assertEqual(200, result.status_code)
            self.assertEqual({"created": expected_new, "unchanged": expected_linked}, result.json)
            return review.json["review"]
        first_token = commit(first, 25, 0)
        landed = store.contacts_path.read_bytes()
        # Model a lost receipt. Exact replay cannot write, and a fresh review
        # of the same identities reports all rows linked without duplication.
        self.assertEqual(409, self.commit_contacts(first, first_token).status_code)
        self.assertEqual(landed, store.contacts_path.read_bytes())
        commit(first, 0, 25)
        self.assertEqual(landed, store.contacts_path.read_bytes())
        # Unsupported oversized records must not turn a mixed source batch
        # into a partial success with silently dropped fields.
        for invalid in ({**rows[25], "phones": [*rows[25]["phones"], "555-9876"]},
                        {**rows[25], "organization": "Synthetic unrepresented field"}):
            with self.subTest(invalid_fields=set(invalid) - set(rows[25])):
                self.assertEqual(422, self.review("contacts", payload([invalid, rows[26]])).status_code)
                self.assertEqual(landed, store.contacts_path.read_bytes())
        self.assertEqual(422, self.review("contacts", payload(rows[25:51])).status_code)
        self.assertEqual(landed, store.contacts_path.read_bytes())
        existing = {c["source"].get("source_id"): c for c in store.contacts("owner")}
        local = existing[identity(rows[24])]
        # An overlap has changed on Android; bulk new-contacts mode must not
        # silently overwrite the already-linked Office contact or its fields.
        overlap = {**rows[24], "name": "Veränderte Quelle", "phones": ["555-8888"]}
        second = payload([overlap, *rows[25:49]])
        commit(second, 24, 1)
        self.assertEqual(local, store.get(local["contact_id"], "owner"))
        third = payload([rows[48], *rows[49:]])
        review = self.review("contacts", third)
        self.assertEqual((3, 1), (review.json["new"], review.json["linked"]))
        frozen = store.contacts_path.read_bytes()
        # Revocation after review denies submit and preserves every earlier
        # committed page. No browser or actual contact is involved.
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET is_admin=0 WHERE id=?", (owner_id,))
            db.execute("INSERT INTO user_permission(user_id, feature, enabled, updated_at) VALUES (?, 'contacts', 0, 'test')", (owner_id,))
            db.commit()
        self.assertEqual(403, self.commit_contacts(third, review.json["review"]).status_code)
        self.assertEqual(frozen, store.contacts_path.read_bytes())
        with app.app_context():
            db = get_db()
            db.execute("DELETE FROM user_permission WHERE user_id=? AND feature='contacts'", (owner_id,))
            db.execute("UPDATE user SET is_admin=1 WHERE id=?", (owner_id,))
            db.commit()
        # A new local APK session cannot replay a previous session's signed
        # review; it must obtain its own fresh review before continuing.
        new_client = app.test_client()
        parser = CsrfMetadata()
        parser.feed(new_client.get("/auth/login", base_url=ORIGIN, headers=APK).get_data(as_text=True))
        self.assertEqual(302, new_client.post("/auth/login", base_url=ORIGIN,
                         headers={**APK, "X-CSRF-Token": parser.token},
                         data={"username": "owner", "password": "test-only-api-password"}).status_code)
        parser = CsrfMetadata()
        parser.feed(new_client.get(PAGE, base_url=ORIGIN, headers=APK).get_data(as_text=True))
        self.mobile, self.headers = new_client, {**APK, "X-CSRF-Token": parser.token}
        self.assertEqual(409, self.commit_contacts(third, review.json["review"]).status_code)
        self.assertEqual(frozen, store.contacts_path.read_bytes())
        commit(third, 3, 1)
        self.assertEqual(manual, store.get(manual["contact_id"], "owner"))
        self.assertEqual(foreign, store.get(foreign["contact_id"], "foreign"))
        owner_imports = [x for x in store.contacts("owner") if x["source"].get("provider") == PROVIDER]
        self.assertEqual(52, len(owner_imports))
        by_key = {x["source"]["source_id"]: x for x in owner_imports}
        self.assertEqual(52, len(by_key))
        for original in rows:
            with self.subTest(id=original["id"]):
                item = by_key[identity(original)]
                fields = item["fields"]
                self.assertEqual("owner", item["owner"])
                self.assertEqual([], item["readers"])
                self.assertEqual([], item["managers"])
                self.assertFalse(ContactStore._can_read(item, "foreign"))
                self.assertEqual(original["name"], fields["display_name"])
                self.assertEqual(original["first_name"], fields["first_name"])
                self.assertEqual(original["last_name"], fields["last_name"])
                wire = store.vcard(item["contact_id"], "owner")
                self.assertIn("BDAY:--0229", wire)
                for number in original["phones"]:
                    self.assertEqual(1, wire.count("TEL:" + number))
                for email in original["emails"]:
                    self.assertEqual(1, wire.count("EMAIL:" + email))
                self.assertEqual(8, sum(line.startswith("TEL:") for line in wire.splitlines()))
                self.assertEqual(8, sum(line.startswith("EMAIL:") for line in wire.splitlines()))
