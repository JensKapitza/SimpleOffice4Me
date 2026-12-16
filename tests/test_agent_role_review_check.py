"""Defensive regressions for the PR-head role review check."""

import json
import unittest
from unittest.mock import Mock, mock_open, patch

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
    return {
        "id": i, "user": {"id": author, "login": "JensKapitza"}, "body": body,
        "created_at": "2026-12-15T00:00:00Z", "updated_at": "2026-12-15T00:00:00Z",
    }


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

    def test_newest_recognizable_marker_with_malformed_result_cannot_be_ignored(self):
        older = comment("qa", 4)
        newer = comment("qa", 5, result="PASS!")
        self.assertEqual(gate.evaluate([older, newer], HEAD)["qa"], "invalid")
        self.assertEqual(gate.evaluate([older, comment("qa", 6, result="PASS!", sha=OLD)], HEAD)["qa"], "pass")

    def test_edited_exact_head_marker_blocks_fallback_to_older_pass(self):
        older = comment("qa", 4)
        edited = dict(
            comment("qa", 5), created_at="2026-12-15T00:00:00Z",
            updated_at="2026-12-15T00:01:00Z",
        )
        self.assertEqual(gate.evaluate([older, edited], HEAD)["qa"], "invalid")
        self.assertEqual(gate.evaluate([older, edited, comment("qa", 6)], HEAD)["qa"], "pass")

    def test_deleted_comment_is_not_in_live_snapshot(self):
        # The status is based on visible comments. Deletion or erasure of the
        # whole marker is not a permanent revocation; keep evidence append-only.
        older = comment("qa", 4)
        blocker = comment("qa", 5, result="blocked")
        self.assertEqual(gate.evaluate([older, blocker], HEAD)["qa"], "blocked")
        self.assertEqual(gate.evaluate([older], HEAD)["qa"], "pass")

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
            self.assertEqual(gate.run(api, HEAD, "https://example.test/run/1"), 0)
        writes = self._writes(api)
        self.assertEqual([args[0] for args in writes], [f"statuses/{HEAD}"] * 2)
        self.assertEqual([args[1]["state"] for args in writes], ["pending", "success"])
        self.assertTrue(all(args[1]["context"] == gate.STATUS for args in writes))

    def test_same_commit_on_another_open_pr_is_not_a_bypass(self):
        api = self._api(candidate=pull(2))
        with patch.dict(gate.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(gate.run(api, HEAD, "https://example.test/run/1"), 0)
        self.assertEqual(self._writes(api)[-1][1]["state"], "failure")

    def test_close_rechecks_remaining_pr_sharing_head(self):
        api = self._api()
        closed = pull(2, state="closed")
        with patch.object(api, "request", return_value=closed):
            heads = gate.affected_heads(api, "pull_request_target", {
                "number": 2, "action": "closed", "pull_request": closed,
            })
        self.assertEqual(heads, [HEAD])
        # PR 1 is the only remaining PR and has all ten attestations.
        self.assertEqual(gate.run(api, heads[0], "https://example.test/run/1"), 0)
        self.assertEqual(self._writes(api)[-1][1]["state"], "success")

    def test_trusted_push_backfill_selects_old_open_main_prs_regardless_of_author_or_draft(self):
        api = Mock()
        api.pages.return_value = [
            dict(pull(1), draft=False, user={"id": OWNER}),
            dict(pull(2, OLD), draft=True, user={"id": 882}, head={"sha": OLD, "repo": {"fork": True}}),
            dict(pull(3, OLD), draft=False, user={"id": 450}),
            pull(4, "c" * 40, base="next"),
            pull(5, "d" * 40, state="closed"),
        ]
        with patch.dict(gate.os.environ, {
            "GITHUB_REPOSITORY": gate.REPO, "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "push", "GITHUB_EVENT_PATH": "fixture-push-event",
            "GITHUB_OUTPUT": "fixture-output", "GH_TOKEN": "fixture",
        }), patch.object(gate.sys, "argv", ["checker", "select-heads"]), patch.object(
            gate, "Github", return_value=api,
        ), patch.object(
            gate.Path, "read_text", return_value=json.dumps({"ref": "refs/heads/main", "deleted": False}),
        ), patch.object(gate.Path, "open", mock_open()) as opened:
            self.assertEqual(gate.main(), 0)
        opened.assert_called_once_with("a", encoding="utf-8")
        opened().write.assert_called_once_with(f"heads={json.dumps([HEAD, OLD])}\n")
        api.pages.assert_called_once_with("pulls?state=open&base=main")
        api.request.assert_not_called()

    def test_backfill_for_an_old_fork_draft_with_no_comments_is_failure(self):
        api = Mock()
        api.pages.side_effect = lambda path: (
            [dict(pull(23, OLD), draft=True, user={"id": 234}, head={"sha": OLD, "repo": {"fork": True}})]
            if path == "pulls?state=open&base=main" else []
        )
        self.assertEqual(gate.affected_heads(api, "push", {"ref": "refs/heads/main"}), [OLD])
        with patch.dict(gate.os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            self.assertEqual(gate.run(api, OLD, "https://example.test/run/1"), 0)
        api.pages.assert_any_call("issues/23/comments")
        self.assertEqual([args[1]["state"] for args in self._writes(api)], ["pending", "failure"])

    def test_backfill_ignores_other_branches_and_deleted_refs(self):
        api = Mock()
        for payload in ({"ref": "refs/heads/next"}, {"ref": "refs/heads/main", "deleted": True}, {}):
            self.assertEqual(gate.affected_heads(api, "push", payload), [])
        api.pages.assert_not_called()

    def test_backfill_cannot_silently_truncate_above_github_matrix_limit(self):
        api = Mock()
        api.pages.return_value = [pull(n, f"{n:040x}") for n in range(1, 258)]
        with self.assertRaisesRegex(ValueError, "too many open main PR heads"):
            gate.affected_heads(api, "push", {"ref": "refs/heads/main"})

    def test_synchronize_rechecks_previous_and_new_head(self):
        api = self._api(states=[pull(1, OLD)])
        self.assertEqual(
            gate.affected_heads(api, "pull_request_target", {
                "number": 1, "action": "synchronize", "before": HEAD, "pull_request": pull(1, OLD),
            }),
            [HEAD, OLD],
        )

    def test_delayed_reopen_selects_event_and_live_head(self):
        api = self._api(states=[pull(1, OLD)])
        self.assertEqual(
            gate.affected_heads(api, "pull_request_target", {
                "number": 1, "action": "reopened", "pull_request": pull(1),
            }),
            [HEAD, OLD],
        )

    def test_manual_reconciliation_from_main_sibling_after_other_pr_retargets(self):
        api = self._api(candidate=pull(2, base="next"))
        payload = {
            "action": "created", "issue": {"pull_request": {"url": "fixture"}, "number": 1},
            "comment": comment("qa", 4, body=gate.RECHECK),
        }
        heads = gate.affected_heads(api, "issue_comment", payload)
        self.assertEqual(heads, [HEAD])
        self.assertEqual(gate.run(api, heads[0], "https://example.test/run/1"), 0)
        self.assertEqual([args[1]["state"] for args in self._writes(api)], ["pending", "success"])
        self.assertNotIn("issues/2/comments", [args[0] for args, _ in api.pages.call_args_list])

    def _publish_cli(self, api):
        with patch.dict(gate.os.environ, {
            "GITHUB_REPOSITORY": gate.REPO, "GITHUB_REF": "refs/heads/main",
            "GITHUB_RUN_ID": "1", "REVIEW_HEAD": HEAD,
            "GITHUB_STEP_SUMMARY": "", "GH_TOKEN": "fixture",
        }), patch.object(gate.sys, "argv", ["checker", "publish"]), patch.object(
            gate, "Github", return_value=api,
        ):
            return gate.main()

    def test_publish_cli_reports_incomplete_roles_as_pr_failure_not_workflow_failure(self):
        api = self._api(candidate=pull(2))
        self.assertEqual(self._publish_cli(api), 0)
        writes = self._writes(api)
        self.assertEqual([args[0] for args in writes], [f"statuses/{HEAD}"] * 2)
        self.assertEqual([args[1]["context"] for args in writes], [gate.STATUS] * 2)
        self.assertEqual([args[1]["state"] for args in writes], ["pending", "failure"])

    def test_publish_cli_reports_complete_roles_as_pr_success(self):
        api = self._api()
        self.assertEqual(self._publish_cli(api), 0)
        self.assertEqual([args[1]["state"] for args in self._writes(api)], ["pending", "success"])

    def test_api_failure_cannot_pass(self):
        api = self._api(fail=True)
        with self.assertRaisesRegex(RuntimeError, "API unavailable"):
            self._publish_cli(api)
        self.assertEqual([args[1]["state"] for args in self._writes(api)], ["pending", "error"])

    def test_status_delivery_failure_raises_and_attempts_error_status(self):
        for unavailable_state in ("pending", "success"):
            api = self._api()

            def request(path, data):
                if data["state"] == unavailable_state:
                    raise RuntimeError("status endpoint unavailable")

            api.request.side_effect = request
            with self.subTest(unavailable_state=unavailable_state), self.assertRaisesRegex(
                RuntimeError, "status endpoint unavailable",
            ):
                self._publish_cli(api)
            writes = self._writes(api)
            expected = ["pending", "error"] if unavailable_state == "pending" else ["pending", "success", "error"]
            self.assertEqual([args[0] for args in writes], [f"statuses/{HEAD}"] * len(expected))
            self.assertEqual([args[1]["state"] for args in writes], expected)

    def test_no_open_main_pull_invalidates_old_status(self):
        api = self._api()
        api.pages.side_effect = lambda path: [pull(1, OLD), pull(2, base="next")]
        self.assertEqual(gate.run(api, HEAD, "https://example.test/run/1"), 0)
        self.assertEqual([args[1]["state"] for args in self._writes(api)], ["pending", "failure"])

    def test_membership_change_after_comment_fetch_cannot_keep_stale_success(self):
        api = self._api()
        api.pages.side_effect = [
            [pull(1)], review_set(), [pull(1), pull(2)],
            [pull(1), pull(2)], review_set(), [], [pull(1), pull(2)],
        ]
        self.assertEqual(gate.run(api, HEAD, "https://example.test/run/1"), 0)
        self.assertEqual(self._writes(api)[-1][1]["state"], "failure")

    def test_owner_comment_deletion_triggers_check_even_when_sender_differs(self):
        payload = {
            "action": "deleted", "issue": {"pull_request": {"url": "fixture"}, "number": 12},
            "comment": comment("qa", 1), "sender": {"id": 345},
        }
        self.assertEqual(gate.get_number("issue_comment", payload), 12)
        payload["comment"] = comment("qa", 2, author=345)
        self.assertIsNone(gate.get_number("issue_comment", payload))

    def test_manual_recheck_is_exact_owner_command_without_parameters(self):
        payload = {
            "action": "created", "issue": {"pull_request": {"url": "fixture"}, "number": 12},
            "comment": comment("qa", 1, body=gate.RECHECK),
        }
        self.assertEqual(gate.get_number("issue_comment", payload), 12)
        payload["comment"] = comment("qa", 1, author=345, body=gate.RECHECK)
        self.assertIsNone(gate.get_number("issue_comment", payload))
        payload["comment"] = comment("qa", 1, body=gate.RECHECK + " 13")
        self.assertIsNone(gate.get_number("issue_comment", payload))
        payload["comment"] = comment("qa", 1, body=gate.RECHECK)
        payload["issue"].pop("pull_request")
        self.assertIsNone(gate.get_number("issue_comment", payload))
        self.assertIsNone(gate.get_number("workflow_dispatch", {}))

    def test_comment_pagination_does_not_discard_pages_or_ignore_scan_limit(self):
        api = gate.Github("synthetic-no-network")
        with patch.object(api, "request", side_effect=[[{}] * 100, [{"last": True}]]):
            self.assertEqual(list(api.pages("issues/1/comments"))[-1], {"last": True})
        with patch.object(api, "request", return_value=[{}] * 100):
            self.assertRaises(ValueError, list, api.pages("issues/1/comments"))
