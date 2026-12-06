"""Authenticated local APK acknowledgements for append-only contact delivery."""
from app import app
from app.android_sync_contact_export import LOCAL_CONTACT_SCOPE
from app.contact_store import ContactStore
from tests.test_android_sync_preview_http import AndroidImportReviewHttpFixture, APK, ORIGIN, PAGE, contact, payload


class AndroidContactDetailsExportHttpTests(AndroidImportReviewHttpFixture):
    def _post(self, step, document, *, headers=None, origin=ORIGIN):
        return self.mobile.post(PAGE + "contact-details-export/" + step, base_url=origin, json=document,
                                headers=self.headers if headers is None else headers)

    def _linked(self, *, scope=LOCAL_CONTACT_SCOPE):
        first = {**contact(), "phones": ["555-1234"], "emails": ["original@example.test"]}
        body = {**payload([first]), "android_scope": scope}
        self.assertEqual(200, self.commit_contacts(body, self.review("contacts", body).json["review"]).status_code)
        store = ContactStore(app.config["DOCUMENT_ROOT"])
        item, = store.contacts("owner")
        return store, body, first, item

    def _office_additions(self, store, item):
        return store.upsert(
            {**item["fields"], "custom_vcard_000_tel": "TEL;TYPE=WORK:555-9876",
             "custom_vcard_000_email": "EMAIL;TYPE=WORK:extra@example.test"},
            "owner", item["contact_id"], metadata={"groups": ["Privat"]},
        )

    def test_exact_local_readback_advances_only_shared_source_baseline(self):
        store, body, first, item = self._linked()
        current = self._office_additions(store, item)
        frozen = store.contacts_path.read_bytes()
        review = self._post("review", body)
        self.assertEqual(200, review.status_code)
        self.assertEqual("private, no-store", review.headers["Cache-Control"])
        self.assertEqual({"phone": "555-9876", "email": "extra@example.test"}, review.json["additions"])
        self.assertNotIn(first["phones"][0], review.get_data(as_text=True))
        self.assertNotIn(first["emails"][0], review.get_data(as_text=True))
        auth = {"batch": body, "review": review.json["review"]}
        self.assertEqual(403, self._post("authorize", auth, headers=APK).status_code)
        self.assertEqual(404, self._post("authorize", auth, origin="http://127.0.0.1:9000").status_code)
        self.assertEqual(409, self._post("authorize", {**auth, "batch": {**body, "enrollment": "d" * 64}}).status_code)
        self.assertEqual({"additions": review.json["additions"]}, self._post("authorize", auth).json)
        self.assertEqual(409, self._post("acknowledge", {**auth, "observed": first}).status_code)
        partial = {**first, "phones": [*first["phones"], "555-9876"]}
        self.assertEqual(409, self._post("acknowledge", {**auth, "observed": partial}).status_code)
        complete = {**partial, "emails": [*first["emails"], "extra@example.test"]}
        self.assertEqual(409, self._post("acknowledge", {**auth, "observed": {**complete, "name": "Changed"}}).status_code)
        self.assertEqual(frozen, store.contacts_path.read_bytes())
        self.assertEqual({"acknowledged": 1}, self._post("acknowledge", {**auth, "observed": complete}).json)
        final = store.get(item["contact_id"], "owner")
        self.assertEqual({k: v for k, v in current.items() if k != "source"},
                         {k: v for k, v in final.items() if k != "source"})
        self.assertEqual(current["source"]["source_id"], final["source"]["source_id"])
        self.assertNotEqual(current["source"]["baseline_v1"], final["source"]["baseline_v1"])
        self.assertEqual("in-sync", self._compare("contacts", {**body, "rows": [complete]}).json["rows"][0]["state"])
        snapshot = store.contacts_path.read_bytes()
        self.assertEqual(409, self._post("acknowledge", {**auth, "observed": complete}).status_code)
        self.assertEqual(snapshot, store.contacts_path.read_bytes())

    def test_account_backed_target_never_receives_an_approval(self):
        store, body, _, item = self._linked(scope="account:fixture")
        self._office_additions(store, item)
        frozen = store.contacts_path.read_bytes()
        self.assertEqual(403, self._post("review", body).status_code)
        self.assertEqual(frozen, store.contacts_path.read_bytes())

    def test_requires_fresh_owned_revision_and_refuses_replacements_or_multiple_additions(self):
        store, body, first, item = self._linked()
        self._office_additions(store, item)
        token = self._post("review", body).json["review"]
        auth = {"batch": body, "review": token}
        store.patch_fields(item["contact_id"], {"nickname": "Updated after review"}, "owner")
        frozen = store.contacts_path.read_bytes()
        self.assertEqual(409, self._post("authorize", auth).status_code)
        self.assertEqual(frozen, store.contacts_path.read_bytes())
        second = store.get(item["contact_id"], "owner")
        store.upsert({**second["fields"], "custom_vcard_000_tel": "TEL:555-9876",
                      "custom_vcard_001_tel": "TEL:555-9999", "custom_vcard_000_email": "EMAIL:extra@example.test"},
                     "owner", item["contact_id"])
        self.assertEqual(409, self._post("review", body).status_code)
        store.upsert({**item["fields"], "phone": "555-0001"}, "owner", item["contact_id"])
        self.assertEqual(409, self._post("review", body).status_code)
        self._office_additions(store, item)
        mixed = {**body, "rows": [{**first, "birthday": "--08-09"}]}
        self.assertEqual(409, self._post("review", mixed).status_code)
