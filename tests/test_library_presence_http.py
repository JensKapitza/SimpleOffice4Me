"""Two physical copies share an ISBN, not a return reminder."""

from app import app
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase


PRESENCE = "/library/presence"
ISBN = "9780140328721"


class LibraryPresenceHttpTests(PublicHttpTestCase):
    def test_exact_copy_and_correct_box_close_just_its_reminder(self):
        root = app.config["DOCUMENT_ROOT"]
        objects = ObjectStore(root)
        library = LibraryStore(root)
        copies = [objects.create({"name": "Book", "type": "book", "identifier": ISBN}, "owner") for _ in range(2)]
        for row, code in zip(copies, ("BOX-A", "BOX-B"), strict=True):
            box = library.create_location(code, "owner", code=code)
            library.assign(row["object_id"], box["location_id"], "owner")
        first, second = [row["object_id"] for row in copies]
        headers = self._csrf_headers(self.client, PRESENCE)

        def observe(action, obj, box, movement_id=""):
            return self.client.post(PRESENCE, json={"action": action, "object_id": obj,
                                                    "box_code": box, "movement_id": movement_id}, headers=headers)

        self.assertEqual(400, observe("take", ISBN, "BOX-A").status_code)
        taken = observe("take", first, "BOX-A")
        self.assertEqual(200, taken.status_code)
        receipt = taken.json["result"]["movement_id"]
        also_taken = observe("take", second, "BOX-B")
        self.assertEqual(200, also_taken.status_code)
        self.assertEqual(409, observe("return", second, "BOX-B", receipt).status_code)
        self.assertEqual(409, observe("return", first, "BOX-B", receipt).status_code)
        self.assertEqual(2, len(LibraryStore(root).pending_presence()))
        self.assertEqual("returned", observe("return", first, "BOX-A", receipt).json["result"]["status"])
        self.assertEqual("already_returned", observe("return", first, "BOX-A", receipt).json["result"]["status"])
        self.assertEqual([second], [row["object_id"] for row in LibraryStore(root).pending_presence()])
        self.assertEqual(1, sum(row["kind"] == "physical_copy_returned" for row in library._read()["events"]))

    def test_registry_changes_never_close_a_reminder_at_the_old_box(self):
        if not hasattr(LibraryStore, "apply_location_code_change"):
            self.skipTest("Location-code registry is not included in this branch")
        root = app.config["DOCUMENT_ROOT"]
        library = LibraryStore(root)
        box_a = library.create_location("Regal A", "owner", code="OLD-A")["location_id"]
        box_b = library.create_location("Regal B", "owner", code="BOX-B")["location_id"]
        item = ObjectStore(root).create({"name": "Exact copy", "type": "book", "identifier": ISBN}, "owner")
        object_id = item["object_id"]
        library.assign(object_id, box_a, "owner")
        headers = self._csrf_headers(self.client, PRESENCE)

        def observe(action, code, movement=""):
            return self.client.post(PRESENCE, headers=headers, json={
                "action": action, "object_id": object_id, "box_code": code, "movement_id": movement,
            })

        def configure(code, operation, target, source=""):
            reviewed = library.plan_location_code_change(code, operation, target, "owner", source=source)
            library.apply_location_code_change(
                code, operation, target, "owner", source=source, expected=reviewed["revision"],
            )

        taken = observe("take", "OLD-A")
        self.assertEqual(200, taken.status_code)
        movement = taken.json["result"]["movement_id"]
        configure("OLD-A", "transfer", box_b, box_a)
        wrong = observe("return", "OLD-A", movement)
        self.assertEqual(409, wrong.status_code)
        self.assertEqual("wrong_box", wrong.json["result"]["status"])
        configure("OLD-A", "deactivate", box_b)
        self.assertEqual(400, observe("return", "OLD-A", movement).status_code)
        configure("SHARED", "create", box_a)
        configure("SHARED", "add", box_b)
        self.assertEqual(400, observe("return", "SHARED", movement).status_code)
        self.assertEqual([object_id], [row["object_id"] for row in library.pending_presence()])
        self.assertFalse(any(row["kind"] == "physical_copy_returned" for row in library._read()["events"]))
        configure("NEW-ALIAS", "create", box_a)
        self.assertEqual("returned", observe("return", "new-alias", movement).json["result"]["status"])
        self.assertEqual("already_returned", observe("return", "NEW-ALIAS", movement).json["result"]["status"])
        self.assertEqual([], library.pending_presence())
        self.assertEqual(1, sum(row["kind"] == "physical_copy_returned" for row in library._read()["events"]))

    def test_requires_admin_and_csrf(self):
        self.assertEqual(302, app.test_client().get(PRESENCE).status_code)
        other = app.test_client()
        self._register(self.client, "viewer")
        self._login(other, "viewer")
        self.assertEqual(403, other.get(PRESENCE).status_code)
        headers = self._csrf_headers(other)
        self.assertEqual(403, other.post(PRESENCE, json={}, headers=headers).status_code)
        self.assertEqual(403, self.client.post(PRESENCE, json={}).status_code)
