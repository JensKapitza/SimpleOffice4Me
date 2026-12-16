"""Defensive regressions for the PR-head role review check."""

import unittest
from unittest.mock import Mock, patch

from tools import check_agent_role_reviews as gate

HEAD = "a" * 40
OLD = "b" * 40
OWNER = 1228189


def comment(role, i, result="pass", sha=HEAD, author=OWNER, body=None):
    if body is None:
        body = (
            f"<!-- simpleoffice-role-review:v1 role={role} head={sha} result={result} -->\n"
            "Beleg: Prüffall für die Änderung im aktuellen Stand\n"
            "Befund: Das erwartete Ergebnis wurde nachvollzogen"
        )
    return {"id": i, "user": {"id": author, "login": "JensKapitza"}, "body": body}


def review_set():
    return [comment(role, i) for i, role in enumerate(gate.ROLES, start=1)]


def pull(number, sha=HEAD, base="main", state="open"):
    return {"number": number, "head": {"sha": sha}, "base": {"ref": base}, "state": state}


class RoleReviewTests(unittest.TestCase):
    def test_requires_exact_set(self):
        comments = review_set()
        self.assertEqual(list(gate.evaluate(comments[:-1], HEAD).values()).count("missing"), 1)
        self.assertEqual(set(gate.evaluate(comments, HEAD).values()), {"pass"})

    def test_does_not_count_stale_unknown_or_impersonated_comment(self):
        comments = [
            comment("qa", 4, sha=OLD), comment("sicherheit", 5, author=123),
            comment("sales", 6), comment("support", 8, body="JensKapitza: support approved"),
        ]
        self.assertEqual(set(gate.evaluate(comments, HEAD).values()), {"missing"})

    def test_blocker_overrides_earlier_pass_until_new_valid_comment(self):
        blocked = comment("qa", 200, "blocked")
        older_pass = comment("qa", 11)
        newer_pass = comment("qa", 205)
        self.assertEqual(gate.evaluate([blocked, older_pass], HEAD)["qa"], "blocked")
        self.assertEqual(gate.evaluate([newer_pass, blocked, older_pass], HEAD)["qa"], "pass")

    def test_allows_justified_not_applicable_only(self):
        valid = comment("marketing", 12, "not-applicable")
        invalid = dict(valid, id=13, body=valid["body"].splitlines()[0] + "\nBeleg: –\nBefund: OK")
        self.assertEqual(gate.evaluate([valid], HEAD)["marketing"], "not-applicable")
        self.assertEqual(gate.evaluate([valid, invalid], HEAD)["marketing"], "invalid")

    def test_quoted_comment_is_not_attestation(self):
        valid = comment("qa", 12)
        quoted = dict(valid, body="Here is the comment:\n" + valid["body"])
        self.assertEqual(gate.evaluate([quoted], HEAD)["qa"], "missing")

    def _api(self, *, candidate=None, states=None, fail=False):
        api = Mock()
        observations = iter(states or [pull(1), pull(1)])
        api.request.side_effect = lambda path, data=None: (
            next(observations) if path == "pulls/1" else {}
        )

        def pages(path):
            if path == "pulls?state=open&base=main":
                if fail:
                    raise RuntimeError("API unavailable")
                return [pull(1)] + ([candidate] if candidate else [])
            return review_set() if path == "issues/1/comments" else []
        api.pages.side_effect = pages
        return api

    @staticmethod
    def _writes(api):
        return [args for args, _ in api.request.call_args_list if args[0].startswith("statuses/")]

    def test_status_is_written_on_pr_head_not_base(self):
        api = self._api()
        with patch.dict(gate.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(gate.run(api, 1, "https://example.test/run/1"), 0)
        writes = self._writes(api)
        self.assertEqual([args[0] for args in writes], [f"statuses/{HEAD}"] * 2)
        self.assertEqual([args[1]["state"] for args in writes], ["pending", "success"])
        self.assertTrue(all(args[1]["context"] == gate.STATUS for args in writes))

    def test_same_commit_on_another_open_pr_is_not_a_bypass(self):
        api = self._api(candidate=pull(2))
        with patch.dict(gate.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(gate.run(api, 1, "https://example.test/run/1"), 1)
        self.assertEqual(self._writes(api)[-1][1]["state"], "failure")

    def test_head_changed_during_run_does_not_get_success(self):
        api = self._api(states=[pull(1), pull(1, OLD)])
        self.assertEqual(gate.run(api, 1, "https://example.test/run/1"), 0)
        self.assertEqual([args[1]["state"] for args in self._writes(api)], ["pending"])

    def test_api_failure_cannot_pass(self):
        api = self._api(fail=True)
        with self.assertRaises(RuntimeError):
            gate.run(api, 1, "https://example.test/run/1")
        self.assertEqual([args[1]["state"] for args in self._writes(api)], ["pending", "error"])

    def test_only_applies_to_open_main_prs(self):
        for pr in (pull(1, base="next"), pull(1, state="closed")):
            api = self._api(states=[pr])
            self.assertEqual(gate.run(api, 1, "https://example.test/run/1"), 0)
            self.assertEqual(self._writes(api), [])

    def test_owner_comment_deletion_triggers_check_even_when_sender_differs(self):
        payload = {
            "action": "deleted", "issue": {"pull_request": {"url": "fixture"}, "number": 12},
            "comment": comment("qa", 1), "sender": {"id": 345},
        }
        self.assertEqual(gate.get_number("issue_comment", payload, ""), 12)
        payload["comment"] = comment("qa", 2, author=345)
        self.assertIsNone(gate.get_number("issue_comment", payload, ""))

    def test_manual_recheck_requires_positive_integer(self):
        self.assertEqual(gate.get_number("workflow_dispatch", {}, "191"), 191)
        for value in ("", "0", "1/2", "1\n", "-1", "main"):
            self.assertRaises(ValueError, gate.get_number, "workflow_dispatch", {}, value)

    def test_comment_pagination_does_not_discard_pages_or_ignore_scan_limit(self):
        api = gate.Github("synthetic-no-network")
        with patch.object(api, "request", side_effect=[[{}] * 100, [{"last": True}]]):
            self.assertEqual(list(api.pages("issues/1/comments"))[-1], {"last": True})
        with patch.object(api, "request", return_value=[{}] * 100):
            self.assertRaises(ValueError, list, api.pages("issues/1/comments"))
