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

    def shutdown(self):
        self.calls.append(("shutdown",))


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

    def test_interrupted_status_closes_without_logout_or_more_queries(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap([b'() "/" INBOX', b'() "/" Sent', b'() "/" Trash'],
                            {'"INBOX"': 12})
            original_status = fake.status

            def status(folder, fields):
                if folder == '"Sent"':
                    fake.calls.append(("status", folder, fields))
                    raise TimeoutError("synthetic")
                return original_status(folder, fields)

            with patch.object(fake, "status", side_effect=status), \
                    patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                report = inventory_account(store, {})
            self.assertFalse(report["complete"])
            self.assertEqual(12, report["messages"])
            self.assertEqual(["", "connection_interrupted", "not_checked"],
                             [row["error"] for row in report["folders"]])
            self.assertEqual(["list", "status", "status", "shutdown"], [call[0] for call in fake.calls])

    def test_interrupted_list_closes_without_logout(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap([], {})
            with patch.object(fake, "list", side_effect=TimeoutError("synthetic")), \
                    patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                with self.assertRaises(TimeoutError):
                    inventory_account(store, {})
            self.assertEqual([("shutdown",)], fake.calls)

    def test_failed_logout_falls_back_to_transport_close(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap([b'() "/" INBOX'], {'"INBOX"': 12})
            with patch.object(fake, "logout", side_effect=OSError("synthetic")), \
                    patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake), \
                    self.assertLogs("app.mail_migration_inventory", level="WARNING"):
                report = inventory_account(store, {})
            self.assertTrue(report["complete"])
            self.assertEqual(["list", "status", "shutdown"], [call[0] for call in fake.calls])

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

    def test_literal_mailbox_list_and_status(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            fake = FakeImap([(b'() "/" {9}', b'Sent Mail'), b'', b'() "/" INBOX'],
                            {'"Sent Mail"': 3, '"INBOX"': 12})
            original_status = fake.status

            def literal_status(folder, fields):
                status, rows = original_status(folder, fields)
                if folder == '"Sent Mail"':
                    return status, [(b'{9}', b'Sent Mail'), rows[0][len(folder):]]
                return status, rows

            with patch.object(fake, "status", side_effect=literal_status), \
                    patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                report = inventory_account(store, {})
            self.assertTrue(report["complete"])
            self.assertEqual(2, report["checked"])
            self.assertEqual(15, report["messages"])
            self.assertEqual(["Sent Mail", "INBOX"], [row["name"] for row in report["folders"]])
            self.assertEqual(["list", "status", "status", "logout"], [call[0] for call in fake.calls])

    def test_literal_status_preserves_identity_and_quoting(self):
        tail = b' (MESSAGES 3 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)'
        for literal, name in [(b'Sent Mail', 'Sent Mail'), (b'&AMk-t&AOk-', '\u00c9t\u00e9'),
                              (b'A"\\B', 'A"\\B'), (b'R&-D', 'R&D')]:
            header = ('{%d}' % len(literal)).encode()
            with self.subTest(name=name):
                self.assertEqual(3, _parse_status([(header, literal), tail], name)["messages"])
                with self.assertRaises(ValueError):
                    _parse_status([(header, literal), tail], 'Other')
        valid = b'INBOX' + tail
        self.assertEqual(3, _parse_status([(b'{9}', b'Sent Mail'), tail, valid], 'INBOX')["messages"])

    def test_malformed_literal_status_cannot_be_hidden(self):
        tail = b' (MESSAGES 3 UNSEEN 0 UIDVALIDITY 123 UIDNEXT 999)'
        valid = b'INBOX' + tail
        for rows in ([(b'{4}', b'INBOX'), tail], [(b'{5}', b'INBOX')],
                     [(b'{5}', b'INBOX'), b''], [(b'Other {5}', b'INBOX'), tail],
                     [(b'{3}', b'A\rB'), tail], [(b'{1}', b'\xff'), tail],
                     [(b'{4100}', b'A' * 4100), tail]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                _parse_status([valid, *rows], 'INBOX')
        with self.assertRaises(ValueError):
            _parse_status([valid, (b'{5}', b'INBOX'), tail], 'INBOX')

    def test_malformed_literal_list_never_queries_status(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            for rows in ([(b'() "/" {4}', b'INBOX'), b''],
                         [(b'() "/" {5}', b'INBOX')],
                         [(b'() "/" {5}', b'INBOX'), b' ()'],
                         [(b'{5}', b'INBOX'), b''],
                         [(b'() "/" {5}', b'INBOX'), b'() "/" Other']):
                fake = FakeImap(rows, {'"INBOX"': 12})
                with self.subTest(rows=rows), \
                        patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                    with self.assertRaisesRegex(ValueError, "inventory incomplete"):
                        inventory_account(store, {})
                self.assertEqual([("list",), ("logout",)], fake.calls)

    def test_list_hierarchy_delimiter_decoding(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            for wire, expected in [(b'NIL', ''), (b'nil', ''), (b'NiL', ''), (b'"/"', '/'),
                                   (b'"."', '.'), (b'" "', ' '), (b'"\\\\"', '\\'), (b'"\\""', '"')]:
                fake = FakeImap([b'() ' + wire + b' INBOX'], {'"INBOX"': 12})
                with self.subTest(wire=wire), \
                        patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                    report = inventory_account(store, {})
                    self.assertTrue(report["complete"])
                    self.assertEqual(expected, report["folders"][0]["delimiter"])
                    self.assertEqual(["list", "status", "logout"], [call[0] for call in fake.calls])

    def test_invalid_hierarchy_delimiter_never_queries_status(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MailStore(directory, b"x" * 32)
            for wire in [b'""', b'"//"', b'"\\q"', b'"\\"', b'"\t"', b'"\x7f"', b'"\xff"', b'"\r"']:
                fake = FakeImap([b'() "/" INBOX', b'() ' + wire + b' Other'], {'"INBOX"': 12})
                with self.subTest(wire=wire), \
                        patch("app.mail_migration_inventory.ImapArchive._connect", return_value=fake):
                    with self.assertRaisesRegex(ValueError, "inventory incomplete"):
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
