"""Synthetic end-to-end Work-time import and reciprocal source reservation tests."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup
from werkzeug.datastructures import MultiDict

from app import app
from app.business_documents import save_invoice_draft, _validate_project_sources
from app.contact_store import ContactStore
from app.customer_credit import CustomerCreditLedger
from app.customer_time_account import CustomerTimeAccountStore, TimeAccountError
from app.customer_time_work_sources import import_work_source, work_candidates
from app.db import ensure_auth_database, get_db
from app.document_store import CONTROL_DIR, atomic_json_write
from app.password_security import hash_password
from app.project_store import ProjectStore
from app.todo_store import TodoStore


MONTH = "2026-12"
DAY = "2026-12-31"
ACTOR = "test-work-owner"
OPEN = {"month": MONTH, "allocation": "36:00", "cadence": "15", "rollover": "initial", "expected_entry_count": "0"}
PRIVATE = "TEST_INTERNAL_NOTE_NEVER_COPY"


def seed_work(root, contact_id, actor=ACTOR, *, minutes=15, day=DAY, status="completed", project_id="", title="TEST Remote support"):
    project = ProjectStore(root).project(project_id) if project_id else ProjectStore(root).create_project({"title": "TEST project"}, actor)
    store = TodoStore(root)
    task = store.add(title, actor, {"project_id": project["project_id"], "contact_id": contact_id})
    entry = store.book_time(task["id"], minutes, PRIVATE, actor, day)
    if status != "needs-action":
        store.update(task["id"], {"status": status}, actor)
    return project, task, entry


class WorkTimeSourceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cid = ContactStore(self.root).upsert({"display_name": "TEST customer"}, ACTOR)["contact_id"]
        self.cid2 = ContactStore(self.root).upsert({"display_name": "TEST other customer"}, ACTOR)["contact_id"]
        self.ledger = CustomerTimeAccountStore(self.root)
        for contact in (self.cid, self.cid2):
            self.ledger.open_period(contact, actor=ACTOR, **OPEN)
        self.project, self.task, self.entry = seed_work(self.root, self.cid)

    def candidates(self, contact=None):
        return work_candidates(self.root, contact or self.cid, MONTH, ACTOR)

    def do_import(self, selection, contact=None):
        import_work_source(self.root, contact or self.cid, MONTH, selection, "TEST public service", ACTOR)

    def test_source_import_snapshot_and_global_reservation(self):
        source, = self.candidates()
        self.assertNotIn(PRIVATE, str(source))
        before_todo = TodoStore(self.root).path.read_bytes()
        before_project = ProjectStore(self.root).path.read_bytes()
        self.do_import(source["selection"])
        account, = CustomerTimeAccountStore(self.root).periods(self.cid)
        self.assertEqual((15, 2145), (account["work_minutes"], account["remaining_minutes"]))
        row, = account["entries"]
        self.assertEqual(self.entry["entry_id"], row["source"]["entry_id"])
        self.assertEqual(self.task["id"], row["source"]["task_id"])
        self.assertEqual(self.project["project_id"], row["source"]["project_id"])
        self.assertEqual(DAY, row["service_date"])
        self.assertNotIn(PRIVATE, str(row))
        self.assertEqual(before_todo, TodoStore(self.root).path.read_bytes())
        self.assertEqual(before_project, ProjectStore(self.root).path.read_bytes())
        self.assertEqual([], self.candidates())
        self.assertEqual([], CustomerCreditLedger(self.root).account(self.cid)["entries"])
        self.assertFalse((self.root / CONTROL_DIR / "invoices").exists())
        with self.assertRaises(TimeAccountError):
            self.do_import(source["selection"])
        # Reassignment and reversal must not release the previously claimed ID.
        TodoStore(self.root).update(self.task["id"], {"contact_id": self.cid2}, ACTOR)
        self.ledger.reverse(self.cid, month=MONTH, entry_id=row["entry_id"], reason="TEST reversal", actor=ACTOR)
        self.assertEqual([], self.candidates(self.cid2))
        self.assertEqual({self.entry["entry_id"]}, self.ledger.reserved_work_ids())
        self.assertEqual([], self.ledger.periods(self.cid2)[0]["entries"])

    def test_reject_stale_wrong_contact_open_grouped_drafts_and_noncanonical(self):
        source, = self.candidates()
        seed_work(self.root, "")
        seed_work(self.root, self.cid2)
        seed_work(self.root, self.cid, status="needs-action")
        seed_work(self.root, self.cid, day="2027-01-01")
        seed_work(self.root, self.cid, day="invalid")
        self.assertEqual([source], self.candidates())
        with self.assertRaises(TimeAccountError):
            self.do_import(source["selection"], self.cid2)
        TodoStore(self.root).update(self.task["id"], {"title": "TEST changed title"}, ACTOR)
        with self.assertRaises(TimeAccountError):
            self.do_import(source["selection"])
        current, = self.candidates()
        self.assertNotEqual(source["selection"], current["selection"])
        path = self.root / CONTROL_DIR / "invoices" / "test-draft.json"
        atomic_json_write(path, {"invoice_id": "test-draft", "status": "draft", "lines": [{
            "project_id": self.project["project_id"], "project_source_type": "time_entry", "project_source_id": self.entry["entry_id"]}]})
        self.assertEqual([], self.candidates())
        with self.assertRaises(TimeAccountError):
            self.do_import(current["selection"])
        path.unlink()
        tasks = TodoStore(self.root).project_tasks(self.project["project_id"], ACTOR)
        ProjectStore(self.root).create_time_group(self.project["project_id"], {"title": "TEST group", "invoice_text": "TEST invoice",
            "entry_ids": [self.entry["entry_id"]], "hours": "0", "minutes": "15"}, ACTOR, tasks)
        self.assertEqual([], self.candidates())
        self.assertEqual([], self.ledger.periods(self.cid)[0]["entries"])

    def test_claim_blocks_group_and_direct_invoice_draft_or_validation(self):
        selected, = self.candidates()
        self.do_import(selected["selection"])
        # Work projection provided its current VTODO tasks (the actual project UI authority).
        tasks = TodoStore(self.root).project_tasks(self.project["project_id"], ACTOR)
        store = ProjectStore(self.root)
        self.assertEqual([], store.billing_projection(self.project["project_id"], ACTOR, tasks)["lines"])
        self.assertEqual([], store.available_time_group_entries(self.project["project_id"], tasks))
        with self.assertRaisesRegex(ValueError, "service-time account"):
            store.create_time_group(self.project["project_id"], {"title": "TEST group", "invoice_text": "TEST invoice", "entry_ids": [self.entry["entry_id"]], "hours": "0", "minutes": "15"}, ACTOR, tasks)
        line = {"project_id": self.project["project_id"], "project_source_type": "time_entry", "project_source_id": self.entry["entry_id"]}
        draft = {"invoice_id": "test-draft", "contact_id": self.cid, "lines": [line]}
        with patch("app.business_documents._invoice_row_from_form", return_value=draft):
            with self.assertRaisesRegex(ValueError, "Vertragszeitkonto"):
                save_invoice_draft(self.root, self.cid, MultiDict(), ACTOR)
        self.assertFalse((self.root / CONTROL_DIR / "invoices" / "test-draft.json").exists())
        # Source validation used during finalization, with the current VTODO projection.
        projection = store.billing_projection(self.project["project_id"], ACTOR, tasks)
        self.assertEqual([], projection["lines"])
        with self.assertRaisesRegex(ValueError, "Vertragszeitkonto"):
            _validate_project_sources(self.root, draft, ACTOR)

    def test_concurrent_imports_only_once_and_rounds_individual_actual_time(self):
        _, _, entry = seed_work(self.root, self.cid, minutes=16)
        selection = next(row["selection"] for row in self.candidates() if row["entry_id"] == entry["entry_id"])
        def attempt(_):
            try:
                self.do_import(selection)
                return "saved"
            except TimeAccountError:
                return "blocked"
        with ThreadPoolExecutor(max_workers=4) as pool:
            result = list(pool.map(attempt, range(4)))
        self.assertEqual(1, result.count("saved"))
        account, = self.ledger.periods(self.cid)
        self.assertEqual((16, 30, 2130), (account["actual_work_minutes"], account["work_minutes"], account["remaining_minutes"]))
        self.assertEqual(1, len(account["entries"]))
        with self.assertRaisesRegex(TimeAccountError, "reserved_reference"):
            self.ledger.book(self.cid, month=MONTH, service_date=DAY, duration="0:15", kind="work", reference=f"WoRk:{entry['entry_id']}", description="TEST", actor=ACTOR)

    def test_import_and_group_compete_under_same_lock(self):
        selection = self.candidates()[0]["selection"]
        tasks = TodoStore(self.root).project_tasks(self.project["project_id"], ACTOR)
        def assign():
            try:
                self.do_import(selection)
                return True
            except TimeAccountError:
                return False
        def group():
            try:
                ProjectStore(self.root).create_time_group(self.project["project_id"], {"title": "TEST group", "invoice_text": "TEST group",
                    "entry_ids": [self.entry["entry_id"]], "hours": "0", "minutes": "15"}, ACTOR, tasks)
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            imported, grouped = pool.submit(assign), pool.submit(group)
            self.assertEqual(1, sum((imported.result(), grouped.result())))
        self.assertEqual([], self.candidates())

    def test_import_and_draft_compete_under_same_lock(self):
        selection = self.candidates()[0]["selection"]
        draft = {"invoice_id": "test-draft", "contact_id": self.cid, "status": "draft", "totals": {}, "lines": [{
            "project_id": self.project["project_id"], "project_source_type": "time_entry", "project_source_id": self.entry["entry_id"]}]}
        def assign():
            try:
                self.do_import(selection)
                return True
            except TimeAccountError:
                return False
        def draft_save():
            try:
                save_invoice_draft(self.root, self.cid, MultiDict(), ACTOR)
                return True
            except ValueError:
                return False
        with patch("app.business_documents._invoice_row_from_form", return_value=draft):
            with ThreadPoolExecutor(max_workers=2) as pool:
                imported, drafted = pool.submit(assign), pool.submit(draft_save)
                self.assertEqual(1, sum((imported.result(), drafted.result())))
        self.assertEqual([], self.candidates())

    def test_invoice_metadata_artifacts_and_orphans(self):
        directory = self.root / CONTROL_DIR / "invoices"
        atomic_json_write(directory / "test-issued.json", {"invoice_id": "test-issued", "lines": []})
        atomic_json_write(directory / "test-issued.einvoice-protocol.json", {"invoice_id": "test-issued", "status": "released"})
        atomic_json_write(directory / "test-issued.snapshot.json", {"invoice_id": "test-issued", "lines": []})
        self.assertEqual(1, len(self.candidates()))
        (directory / "test-issued.json").unlink()
        with self.assertRaisesRegex(TimeAccountError, "unavailable"):
            self.candidates()

    def test_existing_bare_uuid_manual_reference_reserves_work_source(self):
        selected = self.candidates()[0]["selection"]
        with self.assertRaisesRegex(TimeAccountError, "reserved_reference"):
            self.ledger.book(self.cid, month=MONTH, service_date=DAY, duration="0:15", kind="work",
                             reference=self.entry["entry_id"], description="TEST invalid manual source", actor=ACTOR)
        self.ledger.book(self.cid, month=MONTH, service_date=DAY, duration="0:15", kind="work",
                         reference="TEST-old-manual", description="TEST existing manual reference", actor=ACTOR)
        data = self.ledger._read()
        data["accounts"][self.cid][0]["entries"][0]["reference"] = self.entry["entry_id"].upper()
        self.ledger._write(data)
        self.assertEqual([], self.candidates())
        with self.assertRaises(TimeAccountError):
            self.do_import(selected)
        with self.assertRaisesRegex(TimeAccountError, "reserved_reference"):
            self.ledger.book(self.cid2, month=MONTH, service_date=DAY, duration="0:15", kind="work",
                             reference=self.entry["entry_id"], description="TEST duplicate", actor=ACTOR)

    def test_ordinary_draft_does_not_acquire_project_lock(self):
        from app.file_lock import exclusive_file_lock
        draft = {"invoice_id": "test-ordinary", "contact_id": self.cid, "status": "draft", "totals": {}, "lines": [{}]}
        with patch("app.business_documents._invoice_row_from_form", return_value=draft):
            with patch("app.business_documents.exclusive_file_lock", wraps=exclusive_file_lock) as lock:
                save_invoice_draft(self.root, self.cid, MultiDict(), ACTOR)
                self.assertFalse(any(call.args[0].name == ".project-billing.lock" for call in lock.call_args_list))

    def test_corrupt_invoice_blocks_import_without_data_loss(self):
        selection = self.candidates()[0]["selection"]
        path = self.root / CONTROL_DIR / "invoices" / "test-broken.json"
        path.parent.mkdir(parents=True)
        path.write_text("{broken", encoding="utf-8")
        before = self.ledger.path.read_bytes()
        with self.assertRaisesRegex(TimeAccountError, "unavailable"):
            self.do_import(selection)
        self.assertEqual(before, self.ledger.path.read_bytes())
        self.assertEqual("{broken", path.read_text())


class WorkTimeRouteTest(unittest.TestCase):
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
        self.client.post("/auth/register", data={"username": ACTOR, "password": password})
        self.client.post("/auth/login", data={"username": ACTOR, "password": password})
        with app.app_context():
            get_db().execute("INSERT INTO user(username,password,is_admin) VALUES(?,?,0)", ("test-peer", hash_password(password)))
            get_db().commit()
        self.peer = app.test_client()
        self.peer.post("/auth/login", data={"username": "test-peer", "password": password})
        for client in (self.client, self.peer):
            with client.session_transaction() as session:
                session["simpleoffice_language"] = "de"
        contacts = ContactStore(self.root)
        self.cid = contacts.upsert({"display_name": "TEST customer"}, ACTOR)["contact_id"]
        contacts.share(self.cid, ["test-peer"], ACTOR)
        self.url = f"/documents/business/contacts/{self.cid}/time-account"
        self.project, self.task, self.entry = seed_work(self.root, self.cid)
        self.ledger = CustomerTimeAccountStore(self.root)
        self.ledger.open_period(self.cid, actor=ACTOR, **OPEN)

    def test_http_picker_and_forced_post_acl_csrf_and_persistence(self):
        response = self.client.get(self.url)
        self.assertEqual(200, response.status_code)
        self.assertNotIn(PRIVATE, response.get_data(as_text=True))
        select = BeautifulSoup(response.data, "html.parser").find(id="work-selection")
        selection = select.find_all("option")[1]["value"]
        form = {"action": "import_work", "month": MONTH, "work_selection": selection, "work_description": "TEST public text\nnext line",
                "duration": "99:00", "service_date": "2027-01-01"}  # forged fields ignored
        before = self.ledger.path.read_bytes()
        self.assertNotIn("TEST Remote support", self.peer.get(self.url).get_data(as_text=True))
        self.assertEqual(400, self.peer.post(self.url, data=form).status_code)
        with app.app_context():
            uid = get_db().execute("SELECT id FROM user WHERE username=?", ("test-peer",)).fetchone()[0]
            get_db().execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,0,'2026-12-31T00:00:00Z')", (uid, "projects"))
            get_db().commit()
        self.assertNotIn("work-time-import", self.peer.get(self.url).get_data(as_text=True))
        self.assertEqual(403, self.peer.post(self.url, data=form).status_code)
        endpoint = f"/documents/business/projects/invoice-candidates.json?project_id={self.project['project_id']}&contact_id={self.cid}"
        self.assertEqual(403, self.peer.get(endpoint).status_code)
        app.config["TEST_CSRF_PROTECTION"] = True
        self.assertEqual(403, self.client.post(self.url, data=form).status_code)
        self.assertEqual(before, self.ledger.path.read_bytes())
        with self.client.session_transaction() as session:
            token = session["_csrf_token"]
        response = self.client.post(self.url, data={**form, "_csrf_token": token})
        self.assertEqual(303, response.status_code)
        response = self.client.get(self.url)
        text = response.get_data(as_text=True)
        self.assertIn("TEST public text\nnext line", text)
        self.assertNotIn(PRIVATE, text)
        self.assertEqual("35:45", BeautifulSoup(response.data, "html.parser").find(id="time-remaining").get_text(strip=True))
        self.assertEqual(400, self.client.post(self.url, data={**form, "_csrf_token": token}).status_code)
        row, = self.ledger.periods(self.cid)[0]["entries"]
        self.assertEqual((DAY, 15), (row["service_date"], row["actual_minutes"]))

    def test_existing_task_customer_assignment_in_generic_task_editor(self):
        _, task, entry = seed_work(self.root, "")
        self.assertEqual(1, len(work_candidates(self.root, self.cid, MONTH, ACTOR)))
        task_page = BeautifulSoup(self.client.get("/documents/tasks").data, "html.parser")
        picker = task_page.find(id=f"account-contact-{task['id']}")
        self.assertIsNotNone(picker)
        self.assertIsNotNone(picker.find("option", value=self.cid))
        self.client.post(f"/documents/todo/{task['id']}", data={"account_contact_id": self.cid, "return_to": "tasks"})
        sources = work_candidates(self.root, self.cid, MONTH, ACTOR)
        self.assertIn(entry["entry_id"], {row["entry_id"] for row in sources})
        # The task cannot be linked to an unknown/unauthorized contact via this editor.
        self.client.post(f"/documents/todo/{task['id']}", data={"account_contact_id": "not-authorized", "return_to": "tasks"})
        current = next(row for row in TodoStore(self.root).items(ACTOR) if row["id"] == task["id"])
        self.assertEqual(self.cid, current["contact_id"])
        # Raw forged fields and conflicting custom/raw fields have the same guard.
        for fields in ({"contact_id": "not-authorized"}, {"contact_id": "not-authorized", "account_contact_id": "__unchanged__"}):
            self.client.post(f"/documents/todo/{task['id']}", data=fields)
            self.client.post(f"/documents/projects/{task['project_id']}/tasks/{task['id']}", data=fields)
            self.assertEqual(self.cid, next(row for row in TodoStore(self.root).items(ACTOR) if row["id"] == task["id"])["contact_id"])

    def test_existing_customer_cannot_be_reassigned_by_task_editor_without_contact_rights(self):
        contacts = ContactStore(self.root)
        private = contacts.upsert({"display_name": "TEST owner private"}, ACTOR)["contact_id"]
        peer_contact = contacts.upsert({"display_name": "TEST peer contact"}, "test-peer")["contact_id"]
        todos = TodoStore(self.root)
        task_list = todos.create_list({"name": "TEST shared"}, ACTOR)
        todos.update_list(task_list["list_id"], {"permissions": {"test-peer": ["read", "edit"]}}, ACTOR)
        task = todos.add("TEST shared task", ACTOR, {"list_id": task_list["list_id"], "contact_id": private, "project_id": self.project["project_id"]})
        response = self.peer.post(f"/documents/todo/{task['id']}", data={"account_contact_id": peer_contact, "return_to": "tasks"}, follow_redirects=True)
        self.assertIn("Kontaktzuordnung", response.get_data(as_text=True))
        current = next(row for row in todos.items(ACTOR) if row["id"] == task["id"])
        self.assertEqual(private, current["contact_id"])
