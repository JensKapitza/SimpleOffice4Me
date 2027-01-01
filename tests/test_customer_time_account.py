"""Synthetic monthly service-time account tests; no invoice or customer production data."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup

from app import app
from app.contact_store import ContactStore
from app.customer_credit import CustomerCreditLedger
from app.customer_time_account import CustomerTimeAccountStore, TimeAccountError, duration_minutes
from app.db import ensure_auth_database, get_db
from app.document_store import CONTROL_DIR
from app.password_security import hash_password


OPEN = {"action": "open", "month": "2026-12", "allocation": "36:00", "cadence": "15",
        "rollover": "initial", "expected_entry_count": "0"}
BOOK = {"action": "book", "month": "2026-12", "service_date": "2026-12-31", "duration": "33:15",
        "kind": "work", "reference": "TEST-work-1", "description": "TEST remote support\nSecond line"}
NEXT = {**OPEN, "month": "2027-01", "allocation": "6:00", "rollover": "carry", "expected_entry_count": "1"}


class CustomerTimeStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger = CustomerTimeAccountStore(self.temp.name)
        self.cid = "TEST-contact"
        self.open()

    def open(self, **overrides):
        self.ledger.open_period(self.cid, actor="TEST-owner", **({k: v for k, v in OPEN.items() if k != "action"} | overrides))

    def book(self, **overrides):
        self.ledger.book(self.cid, actor="TEST-owner", **({k: v for k, v in BOOK.items() if k != "action"} | overrides))

    def test_exact_minutes_and_carryover(self):
        self.book()
        account = self.ledger.periods(self.cid)[0]
        self.assertEqual((2160, 1995, 165), tuple(account[k] for k in ("allocation_minutes", "work_minutes", "remaining_minutes")))
        self.open(month="2027-01", allocation="6:00", rollover="carry", expected_entry_count="1")
        reopened = CustomerTimeAccountStore(self.temp.name).periods(self.cid)
        self.assertTrue(reopened[0]["closed"])
        self.assertEqual((165, 525), (reopened[1]["carry_minutes"], reopened[1]["remaining_minutes"]))
        with self.assertRaisesRegex(TimeAccountError, "period_order"):
            self.open(month="2027-01", rollover="carry", expected_entry_count="1")
        with self.assertRaisesRegex(TimeAccountError, "closed"):
            self.book(reference="TEST-late")
        with self.assertRaisesRegex(TimeAccountError, "duplicate"):
            self.book(month="2027-01", service_date="2027-01-01", reference="test-WORK-1")
        self.assertEqual(reopened, self.ledger.periods(self.cid))
        self.assertEqual([], self.ledger.periods("TEST-unrelated"))

    def test_rounding_travel_reversal_and_expiry(self):
        self.book(duration="0:16")
        self.book(duration="0:16", kind="travel", reference="TEST-travel")
        before = self.ledger.periods(self.cid)[0]
        self.assertEqual((16, 30, 16, 2130), tuple(before[k] for k in ("actual_work_minutes", "work_minutes", "travel_minutes", "remaining_minutes")))
        self.ledger.reverse(self.cid, month="2026-12", entry_id=before["entries"][0]["entry_id"], reason="TEST wrong time", actor="TEST-owner")
        self.assertTrue(self.ledger.periods(self.cid)[0]["entries"][0]["reversed"])
        self.assertEqual(0, self.ledger.periods(self.cid)[0]["work_minutes"])
        with self.assertRaisesRegex(TimeAccountError, "reversal"):
            self.ledger.reverse(self.cid, month="2026-12", entry_id=before["entries"][0]["entry_id"], reason="TEST կրկ", actor="TEST-owner")
        with self.assertRaisesRegex(TimeAccountError, "stale"):
            self.open(month="2027-01", rollover="expire", expected_entry_count="2")
        self.open(month="2027-01", allocation="6:00", rollover="expire", expected_entry_count="3")
        period = self.ledger.periods(self.cid)[1]
        self.assertEqual((0, 2160, 360), tuple(period[k] for k in ("carry_minutes", "expired_minutes", "remaining_minutes")))

    def test_overrun_never_creates_negative_carry(self):
        self.book(duration="37:00")
        self.assertEqual(-60, self.ledger.periods(self.cid)[0]["remaining_minutes"])
        self.open(month="2027-01", allocation="6:00", rollover="carry", expected_entry_count="1")
        self.assertEqual(0, self.ledger.periods(self.cid)[1]["carry_minutes"])

    def test_concurrent_duplicate_and_invalid_values(self):
        def attempt(_):
            try:
                self.book()
                return "saved"
            except TimeAccountError as exc:
                return str(exc)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(attempt, range(4)))
        self.assertEqual(["duplicate"] * 3 + ["saved"], sorted(results))
        before = self.ledger.path.read_bytes()
        for value in ("-1:00", "0:00", "0:60", "33.25", "NaN", "10000:00"):
            with self.subTest(value=value), self.assertRaisesRegex(TimeAccountError, "duration"):
                duration_minutes(value)
        for override in ({"service_date": "2027-01-01"}, {"service_date": "2026-12-32"}, {"kind": "fee"}, {"reference": " "}):
            with self.subTest(override=override), self.assertRaises(TimeAccountError):
                self.book(**override)
        self.assertEqual(before, self.ledger.path.read_bytes())

    def test_corruption_and_failed_write_never_replace_existing_data(self):
        before = self.ledger.path.read_bytes()
        with patch("app.customer_time_account.atomic_json_write", side_effect=OSError):
            with self.assertRaisesRegex(TimeAccountError, "unavailable"):
                self.book()
        self.assertEqual(before, self.ledger.path.read_bytes())
        self.ledger.path.write_text("{broken", encoding="utf-8")
        with self.assertRaisesRegex(TimeAccountError, "unavailable"):
            self.book()
        self.assertEqual("{broken", self.ledger.path.read_text())


class CustomerTimeRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        saved = {k: app.config.get(k) for k in ("DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION")}
        self.addCleanup(app.config.update, saved)
        self.root = Path(self.temp.name) / "documents"
        app.config.update(TESTING=True, TEST_CSRF_PROTECTION=False, DATABASE=str(Path(self.temp.name) / "users.sqlite"), DOCUMENT_ROOT=str(self.root))
        with app.app_context():
            ensure_auth_database()
        self.client = app.test_client()
        password = "synthetic-test-password"
        self.client.post("/auth/register", data={"username": "test-owner", "password": password})
        self.client.post("/auth/login", data={"username": "test-owner", "password": password})
        with app.app_context():
            get_db().execute("INSERT INTO user(username,password,is_admin) VALUES(?,?,0)", ("test-reader", hash_password(password)))
            get_db().commit()
        self.reader = app.test_client()
        self.reader.post("/auth/login", data={"username": "test-reader", "password": password})
        for client in (self.client, self.reader):
            with client.session_transaction() as session:
                session["simpleoffice_language"] = "de"
        self.contact = ContactStore(self.root).upsert({"display_name": "TEST Vertrag"}, "test-owner")
        self.cid = self.contact["contact_id"]
        self.url = f"/documents/business/contacts/{self.cid}/time-account"
        self.ledger = CustomerTimeAccountStore(self.root)

    def post(self, data, status=303):
        response = self.client.post(self.url, data=data)
        self.assertEqual(status, response.status_code, response.get_data(as_text=True)[:500])
        return response

    def test_http_complete_workflow(self):
        billing = self.client.get(f"/documents/business/contacts/{self.cid}/billing")
        self.assertEqual(200, billing.status_code)
        self.assertIn(self.url, billing.get_data(as_text=True))
        self.assertFalse(self.ledger.path.exists())
        self.post(OPEN)
        self.post(BOOK)
        self.post({**BOOK, "kind": "travel", "reference": "TEST-travel", "duration": "0:30"})
        response = self.client.get(self.url)
        self.assertEqual(200, response.status_code)
        soup = BeautifulSoup(response.data, "html.parser")
        for element_id, value in (("time-allocation", "36:00"), ("time-usage", "33:15"), ("time-remaining", "2:45"), ("time-travel", "0:30")):
            self.assertEqual(value, soup.find(id=element_id).get_text(strip=True))
        self.assertIn("TEST remote support\nSecond line", response.get_data(as_text=True))
        self.post(BOOK, 400)
        self.post(NEXT, 400)  # stale since travel booking
        self.post({**NEXT, "expected_entry_count": "2"})
        soup = BeautifulSoup(self.client.get(self.url).data, "html.parser")
        self.assertEqual("2:45", soup.find(id="time-carry").get_text(strip=True))
        self.assertEqual("8:45", soup.find(id="time-remaining").get_text(strip=True))
        old = BeautifulSoup(self.client.get(self.url, query_string={"period": "2026-12"}).data, "html.parser")
        self.assertEqual("2:45", old.find(id="time-remaining").get_text(strip=True))
        self.assertIsNone(old.find(id="duration"))
        self.assertEqual([], CustomerCreditLedger(self.root).account(self.cid)["entries"])
        self.assertFalse(list((self.root / CONTROL_DIR / "invoices").glob("*.json")))

    def test_booking_and_reversal_ids_visible_in_journal(self):
        self.post(OPEN)
        self.post(BOOK)
        original = self.ledger.periods(self.cid)[0]["entries"][0]["entry_id"]
        self.post({"action": "reverse", "month": "2026-12", "entry_id": original,
                   "reason": "TEST correction"})
        reversal = self.ledger.periods(self.cid)[0]["entries"][1]["entry_id"]
        soup = BeautifulSoup(self.client.get(self.url).data, "html.parser")
        entries = soup.select("#time-entries article")
        self.assertEqual(2, len(entries))
        self.assertEqual([reversal, original], [code.get_text(strip=True) for code in entries[0].select("code")])
        self.assertEqual([original], [code.get_text(strip=True) for code in entries[1].select("code")])

    def test_permission_csrf_and_size_limits_leave_store_unchanged(self):
        self.post(OPEN)
        before = self.ledger.path.read_bytes()
        self.assertEqual(404, self.reader.get(self.url).status_code)
        self.assertEqual(404, self.reader.post(self.url, data=BOOK).status_code)
        ContactStore(self.root).share(self.cid, [], "test-owner", readers=["test-reader"])
        self.assertEqual(403, self.reader.get(self.url).status_code)
        self.assertEqual(403, self.reader.post(self.url, data=BOOK).status_code)
        app.config["TEST_CSRF_PROTECTION"] = True
        self.assertEqual(403, self.client.post(self.url, data=BOOK).status_code)
        self.assertEqual(413, self.client.post(self.url, data={**BOOK, "description": "x" * 17000}).status_code)
        self.assertEqual(415, self.client.post(self.url, json=BOOK).status_code)
        self.assertEqual(before, self.ledger.path.read_bytes())
        with self.client.session_transaction() as session:
            token = session["_csrf_token"]
        self.post({**BOOK, "_csrf_token": token})
        self.assertEqual(1, len(self.ledger.periods(self.cid)[0]["entries"]))

    def test_broken_store_unavailable_and_html_escaped(self):
        self.post(OPEN)
        self.post({**BOOK, "description": "<script>alert('TEST')</script>"})
        body = self.client.get(self.url).get_data(as_text=True)
        self.assertIn("&lt;script&gt;", body)
        self.assertNotIn("<script>alert('TEST')</script>", body)
        self.ledger.path.write_text("{broken", encoding="utf-8")
        self.assertEqual(503, self.client.get(self.url).status_code)
        self.post(BOOK, 503)
        self.assertEqual("{broken", self.ledger.path.read_text())
