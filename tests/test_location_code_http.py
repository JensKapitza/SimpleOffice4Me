"""Authenticated review and confirmation using the original inventory state."""
from app import app
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from bs4 import BeautifulSoup
from tests.http_api_fixture import PublicHttpTestCase


class LocationCodeHttpTests(PublicHttpTestCase):
    endpoint = "/library/locations/codes"

    def setUp(self):
        super().setUp()
        self.store = LibraryStore(app.config["DOCUMENT_ROOT"])
        self.original = self.store.create_location("Regal A", "owner", code="OLD-123")
        self.target = self.store.create_location("Regal B", "owner")

    def review(self, action, target, *, client=None):
        client = client or self.client
        return client.post(self.endpoint + "/review", headers=self._csrf_headers(client, self.endpoint),
                           data={"code": "old-123", "action": action, "target": target})

    @staticmethod
    def token(response):
        form = BeautifulSoup(response.get_data(as_text=True), "html.parser")
        return form.select_one('input[name="confirmation"]')["value"]

    def confirm(self, token):
        return self.client.post(self.endpoint + "/confirm", headers=self._csrf_headers(self.client, self.endpoint),
                                data={"confirmation": token})

    def test_explicit_review_then_shared_and_inactive_states(self):
        target = self.target["location_id"]
        old = self.original["location_id"]
        self.assertEqual(409, self.review("create", target).status_code)
        pending = self.review("add", target)
        self.assertEqual(200, pending.status_code)
        html = pending.get_data(as_text=True)
        for actual in ("Regal A", "Regal B", "Änderung ausdrücklich freigeben"):
            self.assertIn(actual, html)
        self.assertEqual([old], self.store.resolve_location_code("OLD-123")["active"])
        token = self.token(pending)
        self.assertEqual(400, self.confirm(token + "bad").status_code)
        self.assertEqual(303, self.confirm(token).status_code)
        self.assertEqual({old, target}, set(self.store.resolve_location_code("OLD-123")["active"]))
        self.assertEqual(409, self.confirm(token).status_code)

        inactive = self.token(self.review("deactivate", target))
        self.assertEqual(303, self.confirm(inactive).status_code)
        self.assertEqual([target], self.store.resolve_location_code("OLD-123")["inactive"])
        reactivation = self.review("reactivate", target)
        self.assertIn("bisher inaktive Zuordnung", reactivation.get_data(as_text=True))
        self.assertEqual(303, self.confirm(self.token(reactivation)).status_code)
        self.assertEqual("shared", self.store.resolve_location_code("OLD-123")["status"])

    def test_registered_labels_render_exact_code_and_keep_history_inactive(self):
        shelf = self.store.create_location("Barcode-Regal", "owner", code="9780140328721")
        route = self.endpoint + "/label.svg"
        for fmt in ("code128", "qr", "ean13"):
            response = self.client.get(route, query_string={"code": shelf["code"], "label": fmt})
            self.assertEqual(200, response.status_code)
            self.assertEqual("image/svg+xml", response.mimetype)
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertIn(b"<svg", response.data)
        self.assertEqual(400, self.client.get(route, query_string={"code": "OLD-123", "label": "ean13"}).status_code)
        self.assertEqual(404, self.client.get(route, query_string={"code": "UNKNOWN-1", "label": "qr"}).status_code)
        self.assertEqual(302, app.test_client().get(route, query_string={"code": shelf["code"], "label": "ean13"}).status_code)
        plan = self.store.plan_location_code_change(shelf["code"], "deactivate", shelf["location_id"], "owner")
        self.store.apply_location_code_change(shelf["code"], "deactivate", shelf["location_id"], "owner", expected=plan["revision"])
        page = self.client.get(self.endpoint, query_string={"code": shelf["code"], "label": "ean13"})
        self.assertIn("nur historisch", page.get_data(as_text=True))
        self.assertEqual("inactive", self.store.resolve_location_code(shelf["code"])["status"])

    def test_resolver_never_guesses_from_a_shared_or_inactive_barcode(self):
        endpoint = "/library/locations/resolve"
        target = self.target["location_id"]
        old = self.original["location_id"]
        self.assertEqual(old, self.client.get(endpoint, query_string={"code": "old-123"}).get_json()["location"]["location_id"])
        self.assertEqual(303, self.confirm(self.token(self.review("add", target))).status_code)
        both = self.client.get(endpoint, query_string={"code": "old-123"})
        self.assertEqual(409, both.status_code)
        self.assertEqual("shared", both.get_json()["status"])
        self.assertFalse(both.get_json()["found"])
        self.assertEqual({old, target}, {row["location_id"] for row in both.get_json()["choices"]})
        for location in (old, target):
            self.assertEqual(303, self.confirm(self.token(self.review("deactivate", location))).status_code)
        inactive = self.client.get(endpoint, query_string={"code": "old-123"})
        self.assertEqual(409, inactive.status_code)
        self.assertEqual({"code": "OLD-123", "found": False, "status": "inactive", "choices": []}, inactive.get_json())
        self.assertEqual(old, self.client.get(endpoint, query_string={"code": old}).get_json()["location"]["location_id"])

    def test_shared_location_choice_is_required_and_only_the_exact_book_is_assigned(self):
        target = self.target["location_id"]
        old = self.original["location_id"]
        self.assertEqual(303, self.confirm(self.token(self.review("add", target))).status_code)
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        first = store.create({"name": "Atlas", "type": "book", "identifier": "SCANNED-ATLAS-1"}, "owner")
        second = store.create({"name": "Atlas", "type": "book", "identifier": "SCANNED-ATLAS-2"}, "owner")
        self.store.assign(second["object_id"], old, "owner")
        before = self.store._read()
        choices = self.client.get("/library/locations/resolve", query_string={"code": "OLD-123"})
        self.assertEqual(409, choices.status_code)
        self.assertEqual({old, target}, {row["location_id"] for row in choices.json["choices"]})
        self.assertEqual(before, self.store._read(), "Reading location choices must not book stock")
        headers = self._csrf_headers(self.client, "/library")
        start = self.client.post("/library/scan-session", headers=headers,
                                 data={"action": "start", "location_id": target})
        self.assertEqual(200, start.status_code)
        request = {"book_code": "SCANNED-ATLAS-1", "scan_id": "optical-one",
                   "scan_session_id": start.json["session"]["session_id"]}
        wrong = self.client.post("/library/assign", headers=headers, data={**request, "location_id": old})
        self.assertEqual(409, wrong.status_code)
        self.assertIsNone(self.store.assignment(first["object_id"]))
        after = self.client.post("/library/assign", headers=headers, data={**request, "location_id": target})
        self.assertEqual(200, after.status_code)
        self.assertEqual(target, self.store.assignment(first["object_id"])["location_id"])
        self.assertEqual(old, self.store.assignment(second["object_id"])["location_id"])
        repeated = self.client.post("/library/assign", headers=headers, data={**request, "location_id": target})
        self.assertTrue(repeated.json["replayed"])
        self.assertEqual(1, repeated.json["scan_session"]["assigned"])

    def test_all_location_label_outputs_follow_active_registry_and_reject_stale_preview(self):
        from unittest.mock import patch

        from app.library.printer import render_qr_code

        old, target = self.original["location_id"], self.target["location_id"]
        old_code = "OLD-123"
        headers = self._csrf_headers(self.client, "/library")
        form = BeautifulSoup(self.client.get("/library").data, "html.parser")
        self.assertEqual(old_code, form.select_one(f'form[action="/library/locations/{old}/print"] [name=label_code]')["value"])
        request = {"code": old_code, "action": "transfer", "source": old, "target": target}
        review = self.client.post(self.endpoint + "/review", headers=self._csrf_headers(self.client, self.endpoint), data=request)
        self.assertEqual(200, review.status_code)
        self.assertEqual(303, self.confirm(self.token(review)).status_code)
        self.assertEqual(target, self.client.get("/library/locations/resolve", query_string={"code": old_code}).json["location"]["location_id"])
        stale = self.client.post(f"/library/locations/{old}/labels.preview", headers=headers,
                                 data={"label_code": old_code})
        self.assertEqual(409, stale.status_code)
        self.assertEqual({
            "ok": False, "error": "Der gewählte Code ist hier nicht mehr eindeutig aktiv. Bitte neu auswählen.",
        }, stale.get_json())
        with patch("app.library.routes._send_label_image") as printer:
            direct = self.client.post(f"/library/locations/{old}/print", headers=headers, data={"label_code": old_code},
                                      follow_redirects=True)
            self.assertIn("nicht mehr eindeutig aktiv".encode(), direct.data)
            printer.assert_not_called()
        self.assertEqual(409, self.client.post("/library/locations/labels.pdf", headers=headers,
                                             data={"location_id": old}).status_code)

        fallback = self.store.plan_location_code_change("BOX-NEW", "create", old, "owner")
        self.store.apply_location_code_change("BOX-NEW", "create", old, "owner", expected=fallback["revision"])
        # The old form cannot silently select the newly created replacement code.
        self.assertEqual(409, self.client.post(f"/library/locations/{old}/labels.preview", headers=headers,
                                             data={"label_code": old_code}).status_code)
        with patch("app.library.label_routes.render_qr_code", wraps=render_qr_code) as encode:
            png = self.client.post(f"/library/locations/{old}/labels.preview", headers=headers,
                                   data={"label_style": "qr"})
            self.assertEqual(200, png.status_code)
            self.assertEqual("BOX-NEW", encode.call_args.args[0])
            self.assertEqual("Regal A", encode.call_args.kwargs["caption"])
        with patch("app.library.sheet_routes.book_labels_pdf", return_value=b"%PDF-1.4 fixture") as sheet:
            pdf = self.client.post("/library/locations/labels.pdf", headers=headers, data={"location_id": old})
            self.assertEqual(200, pdf.status_code)
            self.assertEqual([("BOX-NEW", "Regal A")], sheet.call_args.args[0])

        with (
            patch("app.library.routes._label_printer_configuration",
                  return_value=(object(), {"label": "Fixture"}, self.store.printer_settings())),
            patch("app.library.routes.render_qr_code", wraps=render_qr_code) as encode,
            patch("app.library.routes._send_label_image", return_value=123) as printer,
        ):
            response = self.client.post(f"/library/locations/{target}/print", headers=headers,
                                        data={"label_code": old_code, "label_style": "qr"})
            self.assertEqual(302, response.status_code)
            self.assertEqual(old_code, encode.call_args.args[0])
            self.assertEqual("Regal B", encode.call_args.kwargs["caption"])
            printer.assert_called_once()

        self.assertEqual(409, self.client.post(f"/library/locations/{target}/labels.preview", headers=headers).status_code)
        shared = self.store.plan_location_code_change(old_code, "reactivate", old, "owner")
        self.store.apply_location_code_change(old_code, "reactivate", old, "owner", expected=shared["revision"])
        self.assertEqual(409, self.client.post(f"/library/locations/{target}/labels.preview", headers=headers,
                                             data={"label_code": old_code}).status_code)
        self.assertEqual(200, self.client.get(self.endpoint + "/label.svg",
                                            query_string={"code": old_code, "label": "qr"}).status_code)

    def test_non_admin_and_stale_review_do_not_change_store(self):
        self._register(self.client, "viewer")
        viewer = app.test_client()
        self._login(viewer, "viewer")
        self.assertEqual(403, self.review("add", self.target["location_id"], client=viewer).status_code)
        self.assertEqual(302, app.test_client().get(self.endpoint).status_code)
        stale = self.token(self.review("add", self.target["location_id"]))
        old = self.original["location_id"]
        change = self.store.plan_location_code_change("OLD-123", "deactivate", old, "owner")
        self.store.apply_location_code_change("OLD-123", "deactivate", old, "owner", expected=change["revision"])
        self.assertEqual(409, self.confirm(stale).status_code)
        self.assertEqual("inactive", self.store.resolve_location_code("OLD-123")["status"])
