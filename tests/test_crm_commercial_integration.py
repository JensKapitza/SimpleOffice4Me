from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.contact_extensions import ContactCRMStore, _external_update_values
from app.contact_management import ContactManagement
from app.contact_store import ContactStore
from app.v3_crm import crm_workspace


class CommercialCRMIntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.contacts = ContactStore(self.root)
        self.crm = ContactCRMStore(self.root)
        self.first = self.contacts.upsert({"display_name": "Muster GmbH", "email": "one@example.test"}, "owner")
        self.second = self.contacts.upsert({"display_name": "Muster GmbH", "email": "two@example.test"}, "owner")
        self.first_id = self.first["contact_id"]
        self.second_id = self.second["contact_id"]

    def test_saved_legacy_form_vcard_and_public_update_are_separate(self):
        before = self.contacts.vcard(self.first_id, "owner")
        self.crm.save(self.first_id, {"gln": "000123", "price_basis": "net",
                                     "creditworthiness": "synthetic-private-note"}, "owner")
        self.crm.save(self.second_id, {"gln": "000987", "price_basis": "gross"}, "owner")
        self.crm.save(self.first_id, {"customer_number": "C-1"}, "owner")
        self.assertEqual("000123", self.crm.record(self.first_id)["gln"])
        self.assertEqual("000987", self.crm.record(self.second_id)["gln"])
        self.assertEqual(before, self.contacts.vcard(self.first_id, "owner"))
        self.contacts.upsert({"display_name": "Muster GmbH", "email": "changed@example.test"},
                             "carddav:owner", self.first_id)
        self.assertEqual("net", self.crm.record(self.first_id)["price_basis"])
        self.assertNotIn("creditworthiness", _external_update_values(self.contacts.get(self.first_id, "owner")))
        token = self.crm.create_update_token(self.first_id, "owner")
        proposal_id = self.crm.submit_proposal(token, {"email": "updated@example.test",
                                                        "creditworthiness": "forbidden"}, "127.0.0.1")
        self.crm.resolve_proposal(proposal_id, "accept", ["email", "creditworthiness"], "owner")
        self.assertEqual("synthetic-private-note", self.crm.record(self.first_id)["creditworthiness"])
        self.crm.save(self.first_id, {"gln": ""}, "owner")
        self.assertEqual("", self.crm.record(self.first_id)["gln"])
        self.assertEqual("net", self.crm.record(self.first_id)["price_basis"])

    def test_invalid_or_uneditable_values_do_not_modify_storage(self):
        self.crm.save(self.first_id, {"price_basis": "net"}, "owner")
        before = self.crm.path.read_bytes()
        with self.assertRaises(ValueError):
            self.crm.save(self.first_id, {"price_basis": "invalid"}, "owner")
        self.contacts.share(self.first_id, [], "owner", readers=["reader"])
        with self.assertRaises(PermissionError):
            self.crm.save(self.first_id, {"price_basis": "gross"}, "reader")
        self.assertEqual(before, self.crm.path.read_bytes())

    def test_private_values_not_added_to_general_audit(self):
        with patch("app.contact_extensions.DocumentStore") as documents:
            self.crm.save(self.first_id, {"creditworthiness": "private-only", "gln": "00077"}, "owner")
        details = documents.return_value.history.record.call_args.args[-1]
        self.assertNotIn("creditworthiness", details["after"])
        self.assertNotIn("gln", details["after"])
        self.assertNotIn("private-only", str(details))
        self.assertIn("creditworthiness", self.crm.record(self.first_id)["history"][-1]["fields"])

    def test_source_commercial_values_block_all_merge_entry_points_without_mutation(self):
        self.crm.save(self.second_id, {"register_number": "FICTIVE"}, "owner")
        management = ContactManagement(self.root)
        before = self.contacts.contacts_path.read_bytes()
        actions = (
            lambda: management.merge(self.first_id, self.second_id, "owner"),
            lambda: management.merge_many([self.first_id, self.second_id], "owner", self.first_id),
            lambda: management.bulk_merge([(self.first_id, self.second_id)], "owner"),
        )
        for action in actions:
            with self.assertRaisesRegex(ValueError, "Quellkontakts"):
                action()
            self.assertEqual(before, self.contacts.contacts_path.read_bytes())
            self.assertEqual("FICTIVE", self.crm.record(self.second_id)["register_number"])

    def test_merge_cannot_grant_new_manager_access_to_target_commercial_data(self):
        self.crm.save(self.first_id, {"gln": "001"}, "owner")
        self.contacts.share(self.second_id, ["other-manager"], "owner")
        with self.assertRaisesRegex(ValueError, "Zugriff"):
            ContactManagement(self.root).merge(self.first_id, self.second_id, "owner")
        self.assertFalse(self.contacts.can_manage(self.first_id, "other-manager"))

    def test_read_only_workspace_never_receives_crm_sidecar_or_timeline(self):
        self.crm.save(self.first_id, {"gln": "000123", "notes": "private CRM note"}, "owner")
        self.crm.add_activity(self.first_id, {"kind": "note", "note": "private activity"}, "owner")
        self.contacts.share(self.first_id, [], "owner", readers=["reader"])
        owner = crm_workspace(self.root, self.first_id, "owner", features={"contacts"})
        self.assertEqual("000123", owner["crm"]["gln"])
        reader = crm_workspace(self.root, self.first_id, "reader", features={"contacts"})
        self.assertEqual({}, reader["crm"])
        self.assertNotIn("private activity", str(reader["timeline"]))

    def test_unreadable_crm_sidecar_is_not_overwritten_by_mutations(self):
        self.crm.save(self.first_id, {"gln": "001"}, "owner")
        corrupted = b"{broken CRM"
        self.crm.path.write_bytes(corrupted)
        actions = (
            lambda: self.crm.save(self.first_id, {"gln": "002"}, "owner"),
            lambda: self.crm.add_activity(self.first_id, {"kind": "note", "note": "new"}, "owner"),
            lambda: self.crm.create_update_token(self.first_id, "owner"),
            lambda: self.crm.submit_proposal("token", {"email": "new@example.test"}, "test"),
            lambda: self.crm.resolve_proposal("proposal", "reject", [], "owner"),
        )
        for action in actions:
            with self.assertRaisesRegex(ValueError, "not readable"):
                action()
            self.assertEqual(corrupted, self.crm.path.read_bytes())


    def test_duplicate_keys_block_crm_write_and_contact_merge(self):
        raw = ('{"records":{"%s":{"gln":"001"},"%s":{}}}'
               % (self.second_id, self.second_id)).encode("utf-8")
        self.crm.path.parent.mkdir(parents=True, exist_ok=True)
        self.crm.path.write_bytes(raw)
        contacts_before = self.contacts.contacts_path.read_bytes()
        management = ContactManagement(self.root)
        actions = (
            lambda: self.crm.save(self.first_id, {"gln": "002"}, "owner"),
            lambda: self.crm.add_activity(self.first_id, {"kind": "note", "note": "new"}, "owner"),
            lambda: management.merge(self.first_id, self.second_id, "owner"),
            lambda: management.merge_many([self.first_id, self.second_id], "owner", self.first_id),
            lambda: management.bulk_merge([(self.first_id, self.second_id)], "owner"),
        )
        for action in actions:
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "readable"):
                action()
            self.assertEqual(raw, self.crm.path.read_bytes())
            self.assertEqual(contacts_before, self.contacts.contacts_path.read_bytes())


class CommercialCRMRouteTests(unittest.TestCase):
    def setUp(self):
        from app import app, db

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.root = base / "documents"
        self.root.mkdir()
        keys = ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")
        previous = {key: app.config.get(key) for key in keys}
        self.addCleanup(lambda: app.config.update(previous))
        app.config.update(TESTING=True, TEST_CSRF_PROTECTION=True,
                          DATABASE=str(base / "users.sqlite"), DOCUMENT_ROOT=str(self.root))
        with app.app_context():
            db.ensure_auth_database()
            conn = db.get_db()
            ids = {}
            for username in ("owner", "reader"):
                ids[username] = conn.execute(
                    "INSERT INTO user(username,password,is_admin) VALUES (?,?,?)",
                    (username, "unused", 0),
                ).lastrowid
            conn.commit()
        self.token = "A" * 43
        self.owner = app.test_client()
        self.reader = app.test_client()
        for username, client in (("owner", self.owner), ("reader", self.reader)):
            with client.session_transaction() as session:
                session.update(user_id=ids[username], _csrf_token=self.token, simpleoffice_language="de")
        contacts = ContactStore(self.root)
        contact = contacts.upsert({"display_name": "Musterfirma"}, "owner")
        self.contact_id = contact["contact_id"]
        contacts.share(self.contact_id, [], "owner", readers=["reader"])
        self.url = f"/documents/contacts/{self.contact_id}/crm"

    def test_manager_roundtrip_and_private_export_boundary(self):
        self.assertEqual(200, self.owner.get(self.url).status_code)
        values = {"_csrf_token": self.token, "gln": "000123", "price_basis": "net",
                  "register_number": "<script>alert(1)</script>", "creditworthiness": "private-credit"}
        response = self.owner.post(self.url, data=values, follow_redirects=True)
        self.assertEqual(200, response.status_code)
        self.assertIn(b'000123', response.data)
        self.assertIn(b'&lt;script&gt;alert(1)&lt;/script&gt;', response.data)
        self.assertNotIn(b'<script>alert(1)</script>', response.data)
        crm = ContactCRMStore(self.root)
        self.assertEqual("net", crm.record(self.contact_id)["price_basis"])
        before = crm.path.read_bytes()
        denied = self.reader.post(self.url, data=values)
        self.assertIn(denied.status_code, (403, 404))
        self.assertIn(self.reader.get(self.url).status_code, (403, 404))
        self.assertEqual(403, self.owner.post(self.url, data={**values, "_csrf_token": ""}).status_code)
        self.assertEqual(200, self.owner.post(self.url, data={**values, "price_basis": "invalid"},
                                              follow_redirects=True).status_code)
        self.assertEqual(before, crm.path.read_bytes())
        exported = self.owner.get("/documents/contacts/crm.csv")
        self.assertEqual(200, exported.status_code)
        self.assertNotIn(b"private-credit", exported.data)
        self.assertNotIn(b"000123", exported.data)
