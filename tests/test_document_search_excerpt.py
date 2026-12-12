"""Document search excerpts use current shared text, not an unrestricted index row."""
from __future__ import annotations

import io
import unittest

from app import app
from app.db import get_db
from app.document_search_excerpt import current_text_excerpt, excerpt_pattern
from app.document_store import DocumentStore
from app.search_query import compile_query
from tests.http_api_fixture import PublicHttpTestCase


class DocumentSearchExcerptTests(unittest.TestCase):
    def metadata(self, text):
        return {"sha256": "a" * 64, "extracted_text": text,
                "text_extraction": {"source_sha256": "a" * 64, "status": "partial"}}

    def snippet(self, query, metadata):
        return current_text_excerpt(metadata, excerpt_pattern(compile_query(query).excerpt_terms))

    def test_phrase_context_and_field_specific_fallback(self):
        meta = self.metadata("Intro " * 400 + "Wichtiger\nLiefertermin <em>Wortgruppe hier</em>")
        literal = self.snippet('text: "wichtiger Liefertermin" AND tag:Versand', meta)
        self.assertEqual("Wichtiger Liefertermin", literal["match"])
        self.assertTrue(literal["before"].startswith("…"))
        self.assertIn("<em>", literal["after"])
        self.assertEqual("", self.snippet('name:Liefertermin', meta)["match"])
        self.assertEqual("", self.snippet('text:Liefertermin NOR foo', meta)["match"])
        self.assertEqual("Liefer", self.snippet('text:Liefer*', meta)["match"])

    def test_stale_and_unconfirmed_sources_do_not_emit_text(self):
        meta = self.metadata("private old term")
        meta["text_extraction"]["source_sha256"] = "b" * 64
        self.assertIsNone(self.snippet("old", meta))
        meta["ocr_text"] = "fresh image words"
        self.assertIsNone(current_text_excerpt(meta, None, image=True))
        self.assertEqual("fresh image words", current_text_excerpt(
            meta, None, image=True, image_ocr_current=True,
        )["before"])


class DocumentSearchExcerptHttpTests(PublicHttpTestCase):
    def test_search_emits_only_escaped_current_visible_excerpt(self):
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        visible = store.import_upload(
            io.BytesIO(("Einleitung " * 300 + "Termin Kolibri <em>beachten</em>").encode()),
            "bericht.txt", "owner",
        )
        hidden = store.import_upload(
            io.BytesIO(b"Termin Kolibri INTERNAL-MAIL-NEVER-SHOW"), "hidden.txt", "owner",
        )
        store.update_metadata(hidden["document_id"],
                              attributes={"chat_attachment": {"visibility": "chat",
                                          "allowed_local_users": ["someone-else"]}}, author="owner")
        url = "/documents/search"
        # The first registered user is admin and can read chat attachments.
        admin_page = self.client.get(url, query_string={"q": "text:Kolibri"})
        self.assertIn("INTERNAL-MAIL-NEVER-SHOW", admin_page.get_data(as_text=True))
        with app.app_context():
            db = get_db()
            db.execute("UPDATE user SET is_admin = 0 WHERE username = ?", ("owner",))
            db.commit()
        response = self.client.get(url, query_string={"q": "text:Kolibri"})
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        html = response.get_data(as_text=True)
        self.assertIn("bericht.txt", html)
        self.assertIn("<mark>Kolibri</mark>", html)
        self.assertIn("&lt;em&gt;beachten&lt;/em&gt;", html)
        self.assertNotIn("INTERNAL-MAIL-NEVER-SHOW", html)
        self.assertNotIn("hidden.txt", html)
        fallback = self.client.get(url, query_string={"q": "name:bericht"}).get_data(as_text=True)
        self.assertIn("data-document-search-excerpt", fallback)
        self.assertNotIn("<mark>", fallback)
        stale = store.get_document(visible["document_id"])
        stale["text_extraction"]["source_sha256"] = "0" * 64
        store._save_document(stale)
        # Keep the older index row on purpose: it may still identify the document,
        # but the stale text must not be copied out to the results page.
        html = self.client.get(url, query_string={"q": "text:Kolibri"}).get_data(as_text=True)
        self.assertIn("bericht.txt", html)
        self.assertNotIn("data-document-search-excerpt", html)
