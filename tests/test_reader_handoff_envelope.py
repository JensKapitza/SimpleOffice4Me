"""Small request-envelope contract for the Reader search handoff."""
from unittest.mock import patch
import unittest

from flask import g, make_response, request
from werkzeug.exceptions import HTTPException

from app import app, verify_browser_request
from app.request_audit import audit_mutation_response


URL = "/documents/reader/synthetic-document"


class ReaderHandoffEnvelopeTests(unittest.TestCase):
    def test_normal_form_bound_is_set_before_csrf(self):
        with app.test_request_context(URL, method="POST",
                                      data={"phrase": "test words", "document_version": "test", "_csrf_token": "fixture"}):
            self.assertEqual("reader.open_book", request.endpoint)

            def csrf_contract():
                self.assertEqual(4096, request.max_content_length)

            with patch("app.protect_browser_mutation", side_effect=csrf_contract) as csrf:
                verify_browser_request()
            csrf.assert_called_once_with()

    def test_wrong_envelope_type_is_rejected_before_csrf(self):
        with app.test_request_context(URL, method="POST", json={"phrase": "test words"}):
            self.assertEqual("reader.open_book", request.endpoint)
            with patch("app.protect_browser_mutation") as csrf:
                with self.assertRaises(HTTPException) as rejection:
                    verify_browser_request()
            self.assertEqual(415, rejection.exception.code)
            csrf.assert_not_called()

    def test_length_metadata_bound_and_lower_existing_limit(self):
        for length in ("4097", ""):
            with self.subTest(length=length), app.test_request_context(
                URL, method="POST", content_type="application/x-www-form-urlencoded",
                environ_overrides={"CONTENT_LENGTH": length}
            ):
                with patch("app.protect_browser_mutation") as csrf:
                    with self.assertRaises(HTTPException) as rejection:
                        verify_browser_request()
                self.assertEqual(413, rejection.exception.code)
                csrf.assert_not_called()
        with app.test_request_context(URL, method="POST", data={"phrase": "test words"}):
            request.max_content_length = 1024
            with patch("app.protect_browser_mutation") as csrf:
                verify_browser_request()
            self.assertEqual(1024, request.max_content_length)
            csrf.assert_called_once_with()

    def test_rejected_form_is_audited_without_inspecting_input_fields(self):
        with app.test_request_context(URL, method="POST", data={"phrase": "test words"}):
            g.user = {"id": 1, "username": "fixture"}
            response = make_response("", 413)
            request_class = type(request._get_current_object())
            with patch.object(request_class, "_load_form_data",
                              side_effect=AssertionError("Rejected form must not be inspected")), \
                    patch("app.request_audit.system_info", return_value={"application_id": "test", "server_name": "demo"}), \
                    patch("app.request_audit.audit") as audit:
                self.assertIs(response, audit_mutation_response(response))
            audit.assert_called_once()
            detail = audit.call_args.kwargs["detail"]
            self.assertEqual([], detail["form_fields"])
            self.assertEqual([], detail["file_fields"])
            self.assertEqual(413, detail["status"])
