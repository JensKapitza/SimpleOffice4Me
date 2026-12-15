"""Regression tests for ISBNs in locally recognized document text."""
import unittest

from app.capture_analysis import isbn_candidates_from_text, isbn_from_text


class CaptureAnalysisIsbnTests(unittest.TestCase):
    def test_invalid_isbn13_is_not_reinterpreted_as_its_valid_isbn10_suffix(self):
        for prefix in ("978", "979"):
            for separator in ("-", " "):
                text = "ISBN " + separator.join((prefix, "0", "306", "40615", "2"))
                with self.subTest(text=text):
                    self.assertEqual("", isbn_from_text(text))
                    self.assertEqual([], isbn_candidates_from_text(text))

    def test_separately_printed_isbn10_remains_eligible(self):
        text = "ISBN 979-0-306-40615-2\nOther edition: ISBN-10 0-8044-2957-X"
        self.assertEqual("9780804429573", isbn_from_text(text))
        self.assertEqual(["9780804429573"], isbn_candidates_from_text(text))

    def test_separate_isbn10s_between_invalid_thirteen_digit_tokens_stay_visible(self):
        chunks = [
            "ISBN 978-0-306-40615-2",
            "ISBN 0-8044-2957-X",
            "ISBN 979-0-306-40615-2",
            "ISBN 0-306-40615-2",
        ]
        text = "\n".join(chunks * 50)
        self.assertEqual(["9780804429573", "9780306406157"], isbn_candidates_from_text(text))
        self.assertEqual("9780804429573", isbn_from_text(text))

    def test_complete_checksum_valid_isbn13s_retain_priority(self):
        text = "ISBN-10 0-8044-2957-X\nISBN 979-0-306-40615-6\nISBN 978-0-306-40615-7"
        self.assertEqual("9790306406156", isbn_from_text(text))
        self.assertEqual(["9790306406156", "9780306406157", "9780804429573"],
                         isbn_candidates_from_text(text))
