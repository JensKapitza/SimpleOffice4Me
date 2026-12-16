"""Main review works on an exact integrated range and is only advisory."""

from contextlib import redirect_stderr, redirect_stdout
import io
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from tools import report_main_role_audit as audit

BASE, HEAD, NEXT = "a" * 40, "b" * 40, "c" * 40
AUTHOR = next(iter(audit.TRUSTED_REVIEWERS))


def issue_body(base=BASE, head=HEAD):
    return "\n".join(("Unrelated project prose", audit.START, "| Feld | Wert |",
                      f"| Basis | {chr(96)}{base}{chr(96)} (Startreferenz) |",
                      f"| Prüfziel | {chr(96)}{head}{chr(96)} |", "| Stand | Läuft |", audit.END))


def comment(role="qa", result="pass", number=1, base=BASE, head=HEAD, author=AUTHOR, extra=""):
    return {
        "id": number, "user": {"id": author}, "created_at": "t1", "updated_at": "t1",
        "body": (f"<!-- simpleoffice-main-role:v1 role={role} base={base} head={head} result={result} -->\n"
                 "Beleg: Vergleich auf exaktem Stand.\nBefund: Verhalten wie im Test erwartet." + extra),
    }


class GithubFixture:
    def __init__(self, *, current=HEAD, comments=(), body=None):
        self.current = current
        self.comments = comments
        self.body = body or issue_body()
        self.requests = []
        self.remaining_bodies = []
        self.response_overrides = {}

    def request(self, path):
        if path in self.response_overrides:
            value = self.response_overrides[path]
            if isinstance(value, Exception):
                raise value
            return value
        self.requests.append(path)
        if path == f"issues/{audit.ISSUE}":
            return {"body": self.remaining_bodies.pop(0) if self.remaining_bodies else self.body}
        if path == "git/ref/heads/main":
            return {"object": {"sha": self.current}}
        if path.startswith("compare/"):
            base = path.split("/")[1].split("...")[0]
            return {"status": "ahead", "merge_base_commit": {"sha": base}, "base_commit": {"sha": base}}
        if path == "issues/345":
            return {"number": 345}
        if path == "issues/456":
            return {"number": 456, "pull_request": {"url": "not-an-improvement-issue"}}
        raise AssertionError(f"Unexpected read: {path}")

    def pages(self, path):
        if path != f"issues/{audit.ISSUE}/comments":
            raise AssertionError(f"Unexpected paginated read: {path}")
        yield from self.comments


class MainRoleAuditTests(unittest.TestCase):
    def test_exact_issue_range_ignores_outside_prose(self):
        self.assertEqual((BASE, HEAD), audit.audit_range(issue_body() + "\n| Basis | fake |"))
        for body in ("", issue_body() + "\n" + audit.START, issue_body().replace(audit.END, ""),
                     issue_body(BASE, BASE), issue_body(head="short"),
                     issue_body().replace("| Stand | Läuft |", "| Basis | wrong |")):
            with self.subTest(body=body), self.assertRaises(ValueError):
                audit.audit_range(body)

    def test_partial_run_never_claims_an_ok_and_is_not_a_command_error(self):
        fake = GithubFixture(comments=[comment()])
        output = io.StringIO()
        with patch.dict(os.environ, {"GH_TOKEN": "fixture"}), patch.object(audit, "Github", return_value=fake):
            with redirect_stdout(output):
                self.assertEqual(0, audit.main())
        self.assertIn("**OFFEN** · **1/10 dokumentiert** · 1 akzeptabel · 0 blockiert", output.getvalue())
        self.assertIn("kein Merge- oder Release-Gate", output.getvalue())
        self.assertNotIn("Verhalten wie im Test erwartet", output.getvalue())

    def test_frozen_complete_scope_distinguishes_new_main_commits(self):
        comments = [comment(role, number=n) for n, role in enumerate(audit.ROLES, 1)]
        comments[2] = comment("zahlen", "improvement", number=3, extra="\nTickets: #345 #345")
        fake = GithubFixture(current=NEXT, comments=comments)
        result = audit.render(*audit.report(fake))
        self.assertIn("**OK** · **10/10 dokumentiert** · 10 akzeptabel · 0 blockiert", result)
        self.assertIn("Neuere Commits sind nicht Teil dieses Befunds", result)
        self.assertIn(f"https://github.com/{audit.REPO}/issues/345", result)
        self.assertEqual(1, fake.requests.count("issues/345"))

    def test_new_range_does_not_inherit_the_previous_approvals(self):
        fake = GithubFixture(current=NEXT, body=issue_body(HEAD, NEXT), comments=[
            comment("qa"), comment("qa", number=2, base=HEAD, head=NEXT, author=0),
            comment("entwicklung", number=3, base=BASE, head=NEXT),
            comment("release", number=4, base=HEAD, head=NEXT, result="not-applicable"),
        ])
        result = audit.render(*audit.report(fake))
        self.assertIn("**OFFEN** · **1/10 dokumentiert** · 1 akzeptabel · 0 blockiert", result)
        self.assertIn("| qa | Offen |", result)
        self.assertIn("| entwicklung | Offen |", result)

    def test_latest_blocker_wins_even_with_later_wrong_range_or_untrusted_ok(self):
        items = [comment(number=1), comment(result="blocked", number=2, extra="\nTickets: #345"),
                 comment(number=3, head=NEXT), comment(number=4, author=0)]
        result = audit.render(*audit.report(GithubFixture(comments=list(reversed(items)))))
        self.assertIn("**BLOCKIERT** · **1/10 dokumentiert** · 0 akzeptabel · 1 blockiert", result)
        self.assertIn("#issuecomment-2", result)

    def test_optional_context_line_but_not_ambiguous_evidence_is_allowed(self):
        item = comment()
        item["body"] = item["body"].replace("\nBeleg: ", "\n16.12.2026 · QA\nBeleg: ")
        self.assertEqual("pass", audit.report(GithubFixture(comments=[item]))[3]["qa"].result)
        item["body"] += "\nBeleg: Ein anderer, widersprüchlicher Nachweis."
        self.assertEqual("invalid", audit.report(GithubFixture(comments=[item]))[3]["qa"].result)

    def test_summary_separates_documented_acceptable_blocked_and_invalid(self):
        invalid = comment("entwicklung", number=4)
        invalid["updated_at"] = "t2"
        rows = [comment("qa", "blocked", number=1, extra="\nTickets: #345"),
                comment("ux", "pass", number=2),
                comment("zahlen", "improvement", number=3, extra="\nTickets: #345"), invalid]
        result = audit.render(*audit.report(GithubFixture(comments=rows)))
        self.assertIn("**BLOCKIERT** · **3/10 dokumentiert** · 2 akzeptabel · 1 blockiert · 1 ungültig", result)
        self.assertNotIn("**OK**", result)

    def test_latest_edited_approval_cannot_resurrect_a_previous_pass(self):
        edited = comment(number=2)
        edited["updated_at"] = "t2"
        rows = audit.report(GithubFixture(comments=[comment(), edited]))[3]
        self.assertEqual(audit.Review("invalid", 2), rows["qa"])

    def test_improvement_requires_an_existing_repo_issue(self):
        for suffix in ("", "\nTickets: #345 typo", f"\nTickets: #{audit.ISSUE}",
                       "\nTickets: #456", "\nTickets: #789"):
            fake = GithubFixture(comments=[comment(result="improvement", extra=suffix)])
            fake.response_overrides["issues/789"] = HTTPError("https://test.invalid", 404, "", None, None)
            with self.subTest(suffix=suffix):
                self.assertEqual("invalid", audit.report(fake)[3]["qa"].result)

    def test_blocker_without_a_public_ticket_cannot_approve_scope(self):
        rows = audit.report(GithubFixture(comments=[comment(result="blocked")]))[3]
        self.assertEqual(audit.Review("blocked", 1), rows["qa"])

    def test_divergence_and_concurrent_range_switch_fail_neutrally(self):
        history = GithubFixture(current=NEXT)
        history.response_overrides[f"compare/{HEAD}...{NEXT}?per_page=1"] = {"status": "diverged"}
        switched = GithubFixture(current=NEXT)
        switched.remaining_bodies = [issue_body(), issue_body(HEAD, NEXT)]
        for fake in (history, switched):
            with self.subTest(fake=fake), self.assertRaises(ValueError):
                audit.report(fake)

    def test_unavailable_github_does_not_print_token_or_raw_error(self):
        result = io.StringIO()
        with patch.dict(os.environ, {"GH_TOKEN": "fixture"}), patch.object(audit, "report") as fetch:
            fetch.side_effect = HTTPError("https://test.invalid/fixture", 403, "sensitive reply", None, None)
            with redirect_stderr(result):
                self.assertEqual(2, audit.main())
        self.assertIn("HTTPError", result.getvalue())
        self.assertNotIn("sensitive reply", result.getvalue())
        self.assertNotIn("fixture", result.getvalue())


if __name__ == "__main__":
    unittest.main()
