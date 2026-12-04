import tempfile
import unittest
from unittest.mock import patch

from app.mail_client import MailStore
from app.mail_migration_inventory import _folder_arg, _parse_status, compare_inventories, inventory_account


class FakeImap:
    def __init__(self, rows, counters):
        self.rows = rows
        self.counters = counters
        self.calls = []

    def list(self):
        self.calls.append(("list",))
        return "OK", self.rows

    def status(self, folder, fields):
        self.calls.append(("status", folder, fields))
        value = self.counters.get(folder)
        if value is None:
            return "NO", []
        return "OK", [folder.encode() + b" (MESSAGES " + str(value).encode() + b" UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)"]

    def logout(self):
        self.calls.append(("logout",))


class MailMigrationInventoryTest(unittest.TestCase):
    def test_inventory_uses_only_read_commands_and_quotes_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap(
                [b'(\\HasNoChildren) "/" INBOX', b'(\\Noselect) "/" Parent',
                 b'(\\Sent) "/" "Sent Mail"'],
                {'"INBOX"': 12, '"Sent Mail"': 5},
            )
            with patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                report = inventory_account(store, {})
            self.assertTrue(report["complete"])
            self.assertEqual(2, report["checked"])
            self.assertEqual(17, report["messages"])
            self.assertEqual(["list", "status", "status", "logout"], [call[0] for call in fake.calls])
            self.assertEqual('"Sent Mail"', fake.calls[2][1])

    def test_failed_counter_not_treated_as_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap([b'(\\HasNoChildren) "/" INBOX'], {})
            with patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                report = inventory_account(store, {})
            self.assertFalse(report["complete"])
            self.assertIsNone(report["folders"][0]["counts"])
            self.assertEqual("status_rejected", report["folders"][0]["error"])

    def test_unknown_list_format_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap([b'unrecognized'], {})
            with patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                with self.assertRaisesRegex(ValueError, "inventory incomplete"):
                    inventory_account(store, {})
            self.assertEqual([("list",), ("logout",)], fake.calls)


    def test_status_reply_must_match_requested_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap([b'(\\HasNoChildren) "/" INBOX'], {})
            wrong = [b'Other (MESSAGES 7 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)']
            with patch.object(fake, "status", return_value=("OK", wrong)), \
                    patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                report = inventory_account(store, {})
            self.assertFalse(report["complete"])
            self.assertIsNone(report["folders"][0]["counts"])
            self.assertEqual("invalid_status", report["folders"][0]["error"])

    def test_status_selects_only_the_requested_mailbox(self):
        other = b'Other (MESSAGES 7 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)'
        inbox = b'"inbox" (MESSAGES 12 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)'
        self.assertEqual(12, _parse_status([other, inbox], "INBOX")["messages"])
        with self.assertRaises(ValueError):
            _parse_status([inbox, inbox], "INBOX")
        quoted = b'"Sent Mail (2026)" (MESSAGES 3 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)'
        self.assertEqual(3, _parse_status([quoted], "Sent Mail (2026)")["messages"])
        with self.assertRaises(ValueError):
            _parse_status([quoted], "sent mail (2026)")
        encoded = b'"&AMk-t&AOk-" (MESSAGES 3 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)'
        self.assertEqual(3, _parse_status([encoded], "Été")["messages"])

    def test_incomplete_matching_status_cannot_be_hidden_by_valid_reply(self):
        valid = b'"inbox" (MESSAGES 12 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)'
        for bad in (b'INBOX (MESSAGES 12)', b'INBOX (MESSAGES 12 UNSEEN)', b'INBOX ()'):
            for rows in ([valid, bad], [bad, valid], [bad]):
                with self.subTest(rows=rows), self.assertRaises(ValueError):
                    _parse_status(rows, "INBOX")
        self.assertEqual(12, _parse_status([b'Other (MESSAGES 1)', valid], "INBOX")["messages"])

    def test_incomplete_matching_status_marks_inventory_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap([b'(\\HasNoChildren) "/" INBOX'], {})
            rows = [b'INBOX (MESSAGES 12 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)',
                    b'INBOX (MESSAGES 12)']
            with patch.object(fake, "status", return_value=("OK", rows)), \
                    patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                report = inventory_account(store, {})
            self.assertFalse(report["complete"])
            self.assertEqual(0, report["checked"])
            self.assertIsNone(report["folders"][0]["counts"])
            self.assertEqual("invalid_status", report["folders"][0]["error"])
            self.assertEqual(("logout",), fake.calls[-1])

    def test_nonexistent_folder_is_not_selectable(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap(
                [b'(\\HasNoChildren) "/" INBOX', b'(\\NonExistent \\Subscribed) "/" Gone',
                 b'(\\Noselect) "/" Parent'],
                {'"INBOX"': 12},
            )
            with patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                report = inventory_account(store, {})
            self.assertTrue(report["complete"])
            self.assertEqual(1, report["selectable"])
            self.assertEqual(12, report["messages"])
            self.assertFalse(report["folders"][1]["selectable"])
            self.assertEqual("", report["folders"][1]["error"])
            self.assertEqual(["list", "status", "logout"], [call[0] for call in fake.calls])

    def test_nonexistent_only_inventory_cannot_be_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap([b'(\\nOnExIsTeNt) "/" Gone'], {})
            with patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                with self.assertRaisesRegex(ValueError, "no selectable"):
                    inventory_account(store, {})
            self.assertEqual([("list",), ("logout",)], fake.calls)

    def test_unsupported_status_rows_cannot_be_hidden_by_valid_reply(self):
        valid = b'INBOX (MESSAGES 12 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)'
        literal = (b'{5}', b'INBOX')
        for bad in ([literal, b' (MESSAGES 1)'], [b'INBOX (MESSAGES 1'],
                    [b'INBOX(MESSAGES 1)'], [b' (MESSAGES 1)']):
            for rows in ([valid, *bad], [*bad, valid]):
                with self.subTest(rows=rows), self.assertRaises(ValueError):
                    _parse_status(rows, "INBOX")
        self.assertEqual(12, _parse_status([None, valid], "INBOX")["messages"])
        self.assertEqual(12, _parse_status([b'Other (MESSAGES 1)', valid], "INBOX")["messages"])

    def test_unsupported_status_marks_inventory_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap([b'(\\HasNoChildren) "/" INBOX'], {})
            rows = [b'INBOX (MESSAGES 12 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)',
                    (b'{5}', b'INBOX'), b' (MESSAGES 1)']
            with patch.object(fake, "status", return_value=("OK", rows)), \
                    patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                report = inventory_account(store, {})
            self.assertFalse(report["complete"])
            self.assertEqual(0, report["checked"])
            self.assertIsNone(report["folders"][0]["counts"])
            self.assertEqual("invalid_status", report["folders"][0]["error"])
            self.assertEqual(("logout",), fake.calls[-1])

    def test_status_rejects_malformed_mailbox_encodings(self):
        counters = b' (MESSAGES 3 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)'
        for raw, name in [(b'Sent Mail', 'Sent Mail'), (b'"&AOk!-"', '\u00e9'),
                          (b'"&AGE-"', 'a')]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                _parse_status([raw + counters], name)
        valid = b'INBOX' + counters
        with self.assertRaises(ValueError):
            _parse_status([b'Broken Mail (MESSAGES 1)', valid], 'INBOX')

    def test_status_counter_ranges_and_valid_mailbox_encodings(self):
        for messages, unseen in [(2**32, 0), (2**32, 2**32)]:
            with self.subTest(messages=messages, unseen=unseen), self.assertRaises(ValueError):
                raw = f'INBOX (MESSAGES {messages} UNSEEN {unseen} UIDVALIDITY 123 UIDNEXT 999)'
                _parse_status([raw.encode()], 'INBOX')
        for name in ['INBOX', 'Sent Mail', '\u00c9t\u00e9', 'R&D', 'Quote" and \\ slash', 'A]B']:
            with self.subTest(name=name):
                raw = (_folder_arg(name).encode()
                       + b' (MESSAGES 4294967295 UNSEEN 0 UIDVALIDITY 4294967295'
                         b' UIDNEXT 4294967295 HIGHESTMODSEQ 18446744073709551615)')
                self.assertEqual(4294967295, _parse_status([raw], name)['messages'])

    def test_only_ascii_inbox_is_case_insensitive(self):
        name = '\u0131nbox'
        raw = _folder_arg(name).encode() + b' (MESSAGES 3 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)'
        self.assertEqual(3, _parse_status([raw], name)['messages'])
        with self.assertRaises(ValueError):
            _parse_status([raw], 'INBOX')
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap([b'() "/" INBOX', b'() "/" ' + _folder_arg(name).encode()],
                            {'"INBOX"': 12, _folder_arg(name): 3})
            with patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                report = inventory_account(store, {})
            self.assertTrue(report["complete"])
            self.assertEqual(15, report["messages"])
            self.assertEqual("", report["folders"][1]["role"])

    def test_invalid_list_names_fail_before_any_status(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            for raw in (b'() "/" Sent Mail', b'() "/" "\xff"', b'() "/" "&AGE-"'):
                fake = FakeImap([b'() "/" INBOX', raw], {'"INBOX"': 12})
                with self.subTest(raw=raw), \
                        patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                    with self.assertRaises(ValueError):
                        inventory_account(store, {})
                self.assertEqual([("list",), ("logout",)], fake.calls)

    def test_mapping_reserves_exact_names_and_never_claims_content_verified(self):
        def folder(name, role="", count=3):
            return {"name": name, "role": role, "selectable": True,
                    "counts": {"messages": count}, "error": ""}

        source = {"folders": [folder("INBOX", "\\inbox"), folder("Gesendet", "\\sent"),
                              folder("Archive", "\\archive"), folder("Local", count=4)]}
        target = {"folders": [folder("inbox", "\\inbox"), folder("Sent", "\\sent", 2),
                              folder("Archive", "\\archive"), folder("Extra")]}
        report = compare_inventories(source, target)
        rows = {row["source"]: row for row in report["rows"]}
        self.assertEqual("exact", rows["INBOX"]["mapping"])
        self.assertEqual("special_use_suggestion", rows["Gesendet"]["mapping"])
        self.assertEqual(-1, rows["Gesendet"]["difference"])
        self.assertEqual("missing", rows["Local"]["mapping"])
        self.assertEqual(["Extra"], report["target_only"])
        self.assertFalse(report["content_verified"])
