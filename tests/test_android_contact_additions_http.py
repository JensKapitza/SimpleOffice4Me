"""Confirmed additions to linked contacts preserve prior values and identities."""
from app import app
from app.contact_store import ContactStore
from tests.test_android_sync_preview_http import AndroidImportReviewHttpFixture, APK, contact, payload


class AndroidContactAdditionsHttpTests(AndroidImportReviewHttpFixture):
    def test_contact_additions_keep_primary_label_groups_and_exact_link(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        first = {**contact(), "emails": ["z@example.test"]}
        body = payload([first, contact("source:2")])
        self.assertEqual(200, self.commit_contacts(body, self.review("contacts", body).json["review"]).status_code)
        target, other = store.contacts("owner")
        key = target["contact_id"]
        # The existing second number has a label that is not carried by the Android snapshot.
        target = store.upsert({**target["fields"], "custom_vcard_000_tel": "TEL;TYPE=WORK:555-2345",
                               "nickname": "Local"}, "owner", key, metadata={"groups": ["Privat"]})
        changed = payload([{**first, "phones": ["555-0001", *first["phones"]],
                            "emails": ["a@example.test", *first["emails"]]}])
        before = store.contacts_path.read_bytes()
        comparison = self._compare("contacts", changed).json["rows"][0]
        self.assertEqual("import", comparison["state"])
        self.assertEqual(["emails", "phones"], comparison["to_office"])
        preview = self._contact_edit(changed)
        self.assertEqual(200, preview.status_code)
        self.assertEqual(["emails", "phones"], preview.json["fields"])
        self.assertNotIn("a@example.test", preview.get_data(as_text=True))
        self.assertEqual(before, store.contacts_path.read_bytes())
        token = preview.json["review"]
        self.assertEqual(409, self._contact_edit({**changed, "enrollment": "d" * 64}, token).status_code)
        self.assertEqual(403, self._contact_edit(changed, token, headers=APK).status_code)
        self.assertEqual(before, store.contacts_path.read_bytes())
        self.assertEqual({"updated": 1, "fields": ["emails", "phones"]}, self._contact_edit(changed, token).json)
        landed = store.get(key, "owner")
        self.assertEqual(target["source"]["source_id"], landed["source"]["source_id"])
        self.assertEqual(other, store.get(other["contact_id"], "owner"))
        self.assertEqual(["Privat"], landed["groups"])
        for field in ("phone", "email", "nickname", "vcard_000_tel"):
            self.assertEqual(target["fields"][field], landed["fields"][field])
        wire = store.vcard(key, "owner")
        self.assertIn("TEL;TYPE=WORK:555-2345", wire)
        self.assertEqual(1, wire.count("TEL:555-0001"))
        self.assertEqual(1, wire.count("EMAIL:a@example.test"))
        self.assertEqual("in-sync", self._compare("contacts", changed).json["rows"][0]["state"])
        committed = store.contacts_path.read_bytes()
        self.assertEqual(409, self._contact_edit(changed, token).status_code)
        self.assertEqual(committed, store.contacts_path.read_bytes())

    def test_contact_detail_removal_blocks_whole_batch_even_with_new_fields(self):
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        first = {**contact(), "emails": ["z@example.test"]}
        body = payload([first])
        self.assertEqual(200, self.commit_contacts(body, self.review("contacts", body).json["review"]).status_code)
        changed = payload([{**first, "name": "Changed on Android", "phones": ["555-0001", "555-2345"],
                            "emails": ["a@example.test", *first["emails"]]}])
        frozen = store.contacts_path.read_bytes()
        preview = self._compare("contacts", changed).json["rows"][0]
        self.assertEqual("review", preview["state"])
        self.assertEqual([], preview["to_office"])
        self.assertEqual([{"field": "phones", "android": ["555-0001", "555-2345"],
                           "office": sorted(first["phones"])}], preview["conflicts"])
        self.assertEqual(409, self._contact_edit(changed).status_code)
        self.assertEqual(frozen, store.contacts_path.read_bytes())
