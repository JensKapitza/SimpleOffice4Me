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

    def test_scan_boundary_does_not_turn_partial_isbn13_into_isbn10(self):
        for prefix, rest in (("9780000003", "126"), ("978-0-00000-3", "-126")):
            for tail in (rest, rest[:-1] + "5"):
                with self.subTest(prefix=prefix, tail=tail):
                    text = "a" * (20_000 - len(prefix)) + prefix + tail
                    self.assertEqual([], isbn_candidates_from_text(text))

    def test_scan_boundary_does_not_hide_trailing_digit(self):
        for prefix in ("9780306406157", "0306406152"):
            with self.subTest(prefix=prefix):
                text = "a" * (20_000 - len(prefix)) + prefix + "9"
                self.assertEqual([], isbn_candidates_from_text(text))

    def test_scan_boundary_accepts_complete_tokens_but_not_lookahead_tokens(self):
        for prefix, expected in (("9780306406157", "9780306406157"),
                                 ("0-8044-2957-X", "9780804429573")):
            with self.subTest(prefix=prefix):
                text = "a" * (20_000 - len(prefix)) + prefix + "\n9780131103627"
                self.assertEqual([expected], isbn_candidates_from_text(text))
        self.assertEqual([], isbn_candidates_from_text("a" * 20_000 + "9780306406157"))

    def test_non_ascii_digits_cannot_shrink_isbn13_to_valid_isbn10(self):
        for digits in ("\u0661\u0662\u0663", "\uff11\uff12\uff13"):
            for separator in ("", "-", " "):
                text = separator.join(("978", digits, "0000003"))
                with self.subTest(text=text):
                    self.assertEqual("", isbn_from_text(text))
                    self.assertEqual([], isbn_candidates_from_text(text))
                    other = text + "\nISBN 0-8044-2957-X"
                    self.assertEqual("9780804429573", isbn_from_text(other))
                    self.assertEqual(["9780804429573"], isbn_candidates_from_text(other))

    def test_unicode_digits_still_reserve_token_boundaries(self):
        text = "978-\u0661-306-40615-2\nISBN 9780306406157"
        self.assertEqual(["9780306406157"], isbn_candidates_from_text(text))
        for text in ("\u06619780306406157", "9780306406157\uff11"):
            self.assertEqual([], isbn_candidates_from_text(text))
