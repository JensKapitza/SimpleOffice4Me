"""Capture inbox: photo analysis, routing, duplicates, honest degradation."""

from __future__ import annotations

import io
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import app
from app.capture_analysis import (
    extract_year,
    isbn_from_text,
    missing_book_fields,
    route_kind,
    title_lines,
)
from app.db import ensure_auth_database, get_db
from app.password_security import hash_password
from tests.test_contextflow_inventory_match import PNG_1PX

OCR_WITH_ISBN = (
    "Der Musterroman\nMax Muster\nVerlag Demo 2021\nISBN 978-3-16-148410-0\n"
)


class CaptureHelperTests(unittest.TestCase):
    def test_isbn_from_text_validates_checksum(self) -> None:
        self.assertEqual("9783161484100", isbn_from_text(OCR_WITH_ISBN))
        self.assertEqual("", isbn_from_text("keine Nummer hier"))
        self.assertEqual("", isbn_from_text("ISBN 9783161484101"))  # bad check digit
        self.assertEqual("9783161484100", isbn_from_text("9783161484100"))
        self.assertEqual("9783161484100", isbn_from_text("ISBN 978 3 16 148410 0"))
        self.assertEqual("9780306406157", isbn_from_text("ISBN 0-306-40615-2"))

    def test_extract_year_bounds(self) -> None:
        self.assertEqual("2021", extract_year(OCR_WITH_ISBN))
        self.assertEqual("", extract_year("ohne Jahr"))
        self.assertEqual("", extract_year("Jahr 1492 und 99999"))

    def test_title_lines_dedupe_and_skip_isbn(self) -> None:
        lines = title_lines(OCR_WITH_ISBN + "Der Musterroman\n")
        self.assertEqual(["Der Musterroman", "Max Muster", "Verlag Demo 2021"], lines)

    def test_route_kind_branches(self) -> None:
        self.assertEqual(
            "book", route_kind("9783161484100", "", False)["kind"])
        routed = route_kind("", "alter Schinken", True, "book")
        self.assertEqual("book", routed["kind"])
        self.assertIn("ISBN fehlt", routed["reason"])
        routed = route_kind("", "Hammer", True, "tool")
        self.assertEqual("object", routed["kind"])
        self.assertIn("Hammer", routed["reason"])
        routed = route_kind("", "", False)
        self.assertEqual("object", routed["kind"])
        self.assertTrue(routed["needs_name"])

    def test_missing_book_fields(self) -> None:
        self.assertEqual(
            ["title", "authors", "year"],
            missing_book_fields({"isbn": "9783161484100", "title": "",
                                 "authors": [], "year": ""}),
        )
        self.assertEqual(
            [],
            missing_book_fields({"isbn": "9783161484100", "title": "T",
                                 "authors": ["A"], "year": "2021"}),
        )


class CaptureRouteTests(unittest.TestCase):
    password = "capture-inbox-test-password"
    keys = (
        "DATABASE",
        "DOCUMENT_ROOT",
        "TESTING",
        "TEST_CSRF_PROTECTION",
        "CONTEXTFLOW_ENABLED",
    )

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.saved = {key: app.config.get(key) for key in self.keys}
        app.config.update(
            DATABASE=str(Path(self.temp.name) / "auth.sqlite"),
            DOCUMENT_ROOT=str(Path(self.temp.name) / "documents"),
            TESTING=True,
            TEST_CSRF_PROTECTION=True,
            CONTEXTFLOW_ENABLED=False,
        )
        with app.app_context():
            ensure_auth_database()
            db = get_db()
            db.execute(
                "INSERT INTO user(username,password,display_name,is_admin,"
                "is_disabled,auth_version,created_at,updated_at)"
                " VALUES (?,?,?, ?,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("admin", hash_password(self.password), "Admin", 1),
            )
            db.commit()
        self.client = self.login("admin")

    def tearDown(self) -> None:
        app.config.update(self.saved)
        self.temp.cleanup()

    def login(self, username: str):
        client = app.test_client()
        page = client.get("/auth/login")
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', page.data)
        self.assertIsNotNone(match)
        assert match is not None
        client.post(
            "/auth/login",
            data={
                "username": username,
                "password": self.password,
                "_csrf_token": match.group(1).decode(),
            },
        )
        return client

    def csrf(self) -> str:
        page = self.client.get("/inventory/capture")
        match = re.search(rb'data-csrf="([^"]+)"', page.data)
        self.assertIsNotNone(match)
        assert match is not None
        return match.group(1).decode()

    def post_photo(self, data: bytes = PNG_1PX, photo_id: str = "photo-1",
                   csrf: str | None = None):
        return self.client.post(
            "/inventory/capture/analyze",
            data={
                "photo": (io.BytesIO(data), "foto.png"),
                "photo_id": photo_id,
                "_csrf_token": csrf if csrf is not None else self.csrf(),
            },
            content_type="multipart/form-data",
        )

    def test_capture_page_renders_with_wiring(self) -> None:
        response = self.client.get("/inventory/capture")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('id="capture-app"', body)
        self.assertIn("/inventory/capture/analyze", body)
        self.assertIn('data-ml-status-url=""', body)
        self.assertNotIn("/contextflow/ml-status", body)
        self.assertIn("js/capture_inbox.js", body)
        self.assertIn('capture="environment"', body)

    def test_capture_page_exposes_ml_status_when_contextflow_is_enabled(self) -> None:
        app.config["CONTEXTFLOW_ENABLED"] = True
        response = self.client.get("/inventory/capture")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'data-ml-status-url="/contextflow/ml-status"', response.data)

    def test_login_required(self) -> None:
        response = app.test_client().get("/inventory/capture")
        self.assertEqual(response.status_code, 302)

    def test_both_ocr_engines_read_the_original_and_expose_book_fields(self) -> None:
        from PIL import Image
        from app.library.object_care import ObjectCareStore
        from app.object_store import ObjectStore

        image = io.BytesIO()
        Image.new("RGB", (271, 420), "white").save(image, format="JPEG")
        raw = image.getvalue()
        rapid_text = "Titel: Das Testbuch\nAutor: Anna Muster\nISBN 9783161484100"
        tesseract_text = ("Titel: Das Testbuch\nVerlag: Demo Verlag\nJahr: 2021"
                          "\nISBN 9780262033848\n<script>synthetic text only</script>")

        def read_original(text, engine):
            def recognize(path, **_kwargs):
                self.assertEqual(raw, path.read_bytes())
                self.assertEqual(".jpg", path.suffix)
                return {"text": text, "status": "completed", "engine": engine,
                        "confidence": 0.98 if engine == "rapidocr" else None, "blocks": []}
            return recognize

        root = app.config["DOCUMENT_ROOT"]
        book = ObjectStore(root).create({"name": "Buchfoto-Test", "type": "book"}, "admin")
        care = ObjectCareStore(root)
        url = f"/library/objects/{book['object_id']}/care/photos"
        with (
            mock.patch("app.object_vision._run_rapidocr", side_effect=read_original(rapid_text, "rapidocr")) as rapid,
            mock.patch("app.object_vision._run_tesseract",
                       side_effect=read_original(tesseract_text, "tesseract")) as classic,
        ):
            preview = self.post_photo(raw, "verified-ocr-original")
            self.assertEqual(200, preview.status_code)
            data = preview.json
            self.assertEqual("book", data["kind"])
            self.assertEqual("Das Testbuch", data["prefill"]["title"])
            self.assertEqual(["Anna Muster"], data["prefill"]["authors"])
            self.assertEqual("Demo Verlag", data["prefill"]["publisher"])
            self.assertEqual("2021", data["prefill"]["year"])
            self.assertEqual("", data["prefill"]["isbn"])
            self.assertEqual(["9783161484100", "9780262033848"], data["ocr"]["isbn_conflict"])
            self.assertEqual(1, data["ocr"]["text"].count("Titel: Das Testbuch"))
            self.assertIn("synthetic text only", data["ocr"]["text"])
            self.assertEqual(["rapidocr", "tesseract"], [x["engine"] for x in data["ocr"]["engines"]])

            upload = {"_csrf_token": self.csrf(), "photo": (io.BytesIO(raw), "fixture.jpg")}
            self.assertEqual(302, self.client.post(url, data=upload).status_code)
            rapid.assert_called_once()
            classic.assert_called_once()
            saved, = care.object_meta(book["object_id"])["photos"]
            self.assertNotIn("analysis", saved)
            condition = self.client.post(url.removesuffix("/photos") + "/conditions", data={
                "_csrf_token": self.csrf(), "photo": (io.BytesIO(raw), "condition.jpg"),
                "state": "good", "rating": "4",
            })
            self.assertEqual(302, condition.status_code)
            self.assertEqual(2, len(care.object_meta(book["object_id"])["photos"]))
            rapid.assert_called_once()
            classic.assert_called_once()

            upload.update(photo=(io.BytesIO(raw), "fixture.jpg"), analyze="1")
            self.assertEqual(302, self.client.post(url, data=upload).status_code)
            photos = care.object_meta(book["object_id"])["photos"]
            recognized, = [p["analysis"] for p in photos if "analysis" in p]
            self.assertEqual(data["ocr"]["text"], recognized["ocr_text"])
            self.assertEqual(data["ocr"]["engines"], recognized["ocr_engines"])
            self.assertEqual(2, rapid.call_count)
            self.assertEqual(2, classic.call_count)

    def test_book_group_keeps_cover_hierarchy_without_isbn_or_vision(self) -> None:
        def block(text, top, height):
            return {"text": text, "confidence": 0.96,
                    "box": [[10, top], [200, top], [200, top + height], [10, top + height]]}

        words = "Anna Muster\nEine Reise\nzum Mond\nEine Geschichte"
        ocr = {"engine": "rapidocr", "status": "completed", "text": words, "confidence": 0.96,
               "blocks": [block("Anna Muster", 16, 12), block("Eine Reise", 54, 35),
                          block("zum Mond", 92, 35), block("Eine Geschichte", 150, 13)]}
        with mock.patch("app.inventory_capture.capture_ocr", return_value=ocr):
            response = self.client.post("/inventory/capture/upload", data={
                "photo": (io.BytesIO(PNG_1PX), "synthetic.png"),
                "client_request_id": "a" * 32, "batch_id": "b" * 32, "_csrf_token": self.csrf(),
            })
        self.assertIn(response.status_code, (200, 201))
        result = response.json["entry"]["analysis"]
        self.assertEqual("book", result["kind"])
        self.assertEqual("", result["isbn"])
        self.assertEqual(words, result["ocr"]["text"])
        self.assertEqual("Eine Reise zum Mond", result["prefill"]["title"])
        self.assertIn("Anna Muster", result["prefill"]["authors"])

    def test_book_via_isbn_with_duplicate_hint(self) -> None:
        # No block geometry in this OCR mock, so no line may become the
        # title without typographic evidence: the title stays empty and
        # missing, while ISBN routing and the duplicate hint still work.
        ocr = {"text": OCR_WITH_ISBN, "engine": "rapidocr", "status": "completed",
               "characters": 60, "confidence": 90, "blocks": [], "error": ""}
        ml = {"available": False, "label": "", "item_type": "", "isbn": "",
              "provider": "", "provider_label": "", "model": "",
              "error": "ML: Ollama nicht erreichbar"}
        dup = {"object_id": "obj-1", "display_id": "7",
               "name": "Der Musterroman"}
        with (
            mock.patch("app.inventory_capture.capture_ocr", return_value=ocr),
            mock.patch("app.inventory_capture.capture_ml_label",
                       return_value=ml),
            mock.patch("app.inventory._find_exact", return_value=dup),
            mock.patch("app.library.routes._book_item", return_value=None),
            mock.patch("app.inventory_capture.capture_metadata",
                       return_value={}),
        ):
            response = self.post_photo()
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual("photo-1", payload["photo_id"])
        self.assertEqual("book", payload["kind"])
        self.assertEqual("9783161484100", payload["isbn"])
        self.assertEqual("", payload["prefill"]["title"])
        self.assertIn("title", payload["missing_fields"])
        self.assertIn("authors", payload["missing_fields"])
        self.assertEqual(1, len(payload["duplicates"]))
        self.assertEqual("obj-1", payload["duplicates"][0]["object_id"])
        self.assertFalse(payload["ml"]["available"])

    def test_book_with_cover_blocks_prefills_hierarchy(self) -> None:
        # Invented cover lines with typographic evidence: a small author
        # line above a tall two-line title plus a smaller subtitle.
        def block(text, center_y, height, confidence=0.98):
            y0, y1 = center_y - height / 2.0, center_y + height / 2.0
            return {"text": text, "confidence": confidence,
                    "box": [[100.0, y0], [200.0, y0],
                            [200.0, y1], [100.0, y1]]}

        blocks = [
            block("Jonas Berger", 24.0, 28.0),
            block("WILDER", 76.0, 100.0),
            block("GARTEN", 128.0, 77.0),
            block("für", 156.0, 30.0),
            block("kleine Entdecker", 178.0, 65.0),
            block("9783161484100", 260.0, 22.0),
        ]
        ocr = {"text": "\n".join(item["text"] for item in blocks),
               "engine": "rapidocr", "status": "completed",
               "characters": 120, "confidence": 0.97,
               "blocks": blocks, "error": ""}
        ml = {"available": False, "label": "", "item_type": "", "isbn": "",
              "provider": "", "provider_label": "", "model": "",
              "error": "ML: Ollama nicht erreichbar"}
        with (
            mock.patch("app.inventory_capture.capture_ocr", return_value=ocr),
            mock.patch("app.inventory_capture.capture_ml_label",
                       return_value=ml),
            mock.patch("app.inventory_capture.capture_metadata",
                       return_value={}),
        ):
            response = self.post_photo()
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual("book", payload["kind"])
        prefill = payload["prefill"]
        self.assertEqual("WILDER GARTEN", prefill["title"])
        self.assertEqual(["Jonas Berger"], prefill["authors"])
        self.assertIn("kleine Entdecker", prefill["description"])
        self.assertEqual("ocr-hierarchie", prefill["metadata_source"])
        self.assertNotIn("title", payload["missing_fields"])

    def test_hammer_routes_to_object_with_ml_label(self) -> None:
        ocr = {"text": "", "engine": "rapidocr", "status": "no-text",
               "characters": 0, "confidence": None, "error": ""}
        ml = {"available": True, "label": "Hammer", "item_type": "tool",
              "isbn": "", "provider": "local",
              "provider_label": "Ollama (lokal)", "model": "llama3.2-vision",
              "error": ""}
        with (
            mock.patch("app.inventory_capture.capture_ocr", return_value=ocr),
            mock.patch("app.inventory_capture.capture_ml_label",
                       return_value=ml),
        ):
            response = self.post_photo()
        payload = response.get_json()
        self.assertEqual("object", payload["kind"])
        self.assertIn("Hammer", payload["kind_reason"])
        self.assertEqual("Hammer", payload["prefill"]["name"])
        self.assertEqual([], payload["missing_fields"])
        self.assertEqual("llama3.2-vision", payload["ml"]["model"])

    def test_book_cover_ml_title_and_author_prefill_when_ocr_has_no_text(self) -> None:
        ocr = {"text": "", "engine": "rapidocr", "status": "no-text",
               "characters": 0, "confidence": None, "error": ""}
        ml = {"available": True,
              "label": "Unnützes Wissen für kleine Klugscheißer",
              "item_type": "book", "isbn": "",
              "subtitle": "für kleine Klugscheißer",
              "authors": ["Lena Hoffmann"],
              "note": "Großer Haupttitel; kleinere Unterzeile; Mythologie Edition.",
              "tags": ["Mythologie", "Buch"],
              "provider": "meta", "provider_label": "Meta Muse Spark",
              "model": "muse-spark-1.3-contributor", "error": ""}
        with (
            mock.patch("app.inventory_capture.capture_ocr", return_value=ocr),
            mock.patch("app.inventory_capture.capture_ml_label", return_value=ml),
            mock.patch("app.inventory_capture.capture_metadata", return_value={}),
        ):
            response = self.post_photo()
        payload = response.get_json()
        self.assertEqual("book", payload["kind"])
        self.assertEqual(ml["label"], payload["prefill"]["title"])
        self.assertEqual(["Lena Hoffmann"], payload["prefill"]["authors"])
        self.assertIn("Untertitel: für kleine Klugscheißer", payload["prefill"]["description"])

    def test_degraded_analysis_without_backends(self) -> None:
        ocr = {"text": "", "engine": "", "status": "unavailable",
               "characters": 0, "confidence": None,
               "error": "RapidOCR ist nicht installiert"}
        ml = {"available": False, "label": "", "item_type": "", "isbn": "",
              "provider": "", "provider_label": "", "model": "",
              "error": "ML: Ollama nicht erreichbar"}
        with (
            mock.patch("app.inventory_capture.capture_ocr", return_value=ocr),
            mock.patch("app.inventory_capture.capture_ml_label",
                       return_value=ml),
        ):
            response = self.post_photo()
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual("object", payload["kind"])
        self.assertTrue(payload["needs_name"])
        self.assertEqual(["name"], payload["missing_fields"])
        self.assertEqual(
            "Lokale OCR-Auswertung fehlgeschlagen.", payload["ocr"]["error"]
        )

    def test_invalid_photo_rejected(self) -> None:
        response = self.post_photo(data=b"kein-bild")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["ok"])

    def test_missing_photo_id_rejected(self) -> None:
        response = self.post_photo(photo_id="")
        self.assertEqual(response.status_code, 400)

    def test_mock_backend_reported_not_faked(self) -> None:
        from app.contextflow.vision import MockBlockedError

        with mock.patch(
            "app.contextflow.vision.suggest_inventory_object",
            side_effect=MockBlockedError("kein Meta-Modell verfügbar"),
        ):
            from app.inventory_capture import capture_ml_label

            result = capture_ml_label(b"fake-png-bytes", "")
        self.assertFalse(result["available"])
        self.assertEqual(
            "ML-Analyse ist vorübergehend nicht verfügbar.", result["error"]
        )


class CaptureAdoptTests(CaptureRouteTests):
    def test_book_adopt_and_token_replay(self) -> None:
        token = "ab" * 16
        form = {
            "title": "Der Musterroman",
            "isbn": "9783161484100",
            "authors": "Max Muster",
            "published_date": "2021",
            "publisher": "Verlag Demo",
            "item_type": "book",
            "metadata_source": "capture-inbox",
            "photo": (io.BytesIO(PNG_1PX), "foto.png"),
            "capture_request_id": token,
            "response_format": "json",
            "library_return": "",
            "_csrf_token": self.csrf(),
        }
        first = self.client.post(
            "/inventory/books", data=form, content_type="multipart/form-data")
        self.assertEqual(first.status_code, 200)
        saved = first.get_json()
        self.assertTrue(saved["ok"])
        self.assertTrue(saved["saved"])
        self.assertTrue(saved["detail_url"].endswith(saved["object_id"]))
        self.assertIn("Der Musterroman", saved["name"])
        form["photo"] = (io.BytesIO(PNG_1PX), "foto.png")
        replay = self.client.post(
            "/inventory/books", data=form, content_type="multipart/form-data")
        retried = replay.get_json()
        self.assertTrue(retried["ok"])
        self.assertFalse(retried["saved"])
        self.assertTrue(retried["retried"])
        self.assertEqual(saved["object_id"], retried["object_id"])


if __name__ == "__main__":
    unittest.main()
