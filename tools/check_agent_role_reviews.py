"""Evaluate authentic role-review comments without executing pull-request code."""

import json
import os
import re
import sys
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROLES = (
    "produktleitung", "markt", "zahlen", "ux", "entwicklung",
    "qa", "release", "sicherheit", "marketing", "support",
)
TRUSTED_REVIEWERS = frozenset({1228189})  # GitHub user ID of JensKapitza (not display name).
STATUS = "agent-role-reviews"
REPO = "JensKapitza/SimpleOffice4Me"
BASE = "main"
SHA = re.compile(r"[0-9a-f]{40}")
HEADER = re.compile(
    r"<!-- simpleoffice-role-review:v1 role=([a-z]+) head=([0-9a-f]{40})"
    r" result=([a-z-]+) -->"
)
MAX_PAGES = 30


def substantive(value):
    """Minimum structure, not an automated judgement of review quality."""
    return len(value.strip()) >= 16 and len(re.findall(r"\w+", value)) >= 3


def evaluate(comments, head):
    latest = {}
    for comment in comments:
        author = (comment.get("user") or {}).get("id")
        comment_id = comment.get("id")
        if author not in TRUSTED_REVIEWERS or type(comment_id) is not int:
            continue
        lines = (comment.get("body") or "").splitlines()
        match = HEADER.fullmatch(lines[0]) if lines else None
        if not match:
            continue
        role, reviewed_head, result = match.groups()
        if role not in ROLES or reviewed_head != head:
            continue
        previous = latest.get(role)
        if previous is not None and previous[0] >= comment_id:
            continue
        evidence = len(lines) >= 3 and lines[1].removeprefix("Beleg: ")
        finding = len(lines) >= 3 and lines[2].removeprefix("Befund: ")
        if (
            result not in {"pass", "not-applicable", "blocked"}
            or not evidence
            or not finding
            or not lines[1].startswith("Beleg: ")
            or not lines[2].startswith("Befund: ")
            or not substantive(evidence)
            or not substantive(finding)
        ):
            result = "invalid"
        latest[role] = (comment_id, result)

    return {role: latest.get(role, (None, "missing"))[1] for role in ROLES}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Github:
    def __init__(self, token):
        self.opener = build_opener(NoRedirect())
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        }

    def request(self, path, data=None):
        body = json.dumps(data).encode("utf-8") if data is not None else None
        request = Request(f"https://api.github.com/repos/{REPO}/{path}", body, self.headers)
        with self.opener.open(request, timeout=15) as response:
            return json.load(response)

    def pages(self, path):
        # Exhaust the collection; a count limit must not silently discard blockers.
        sep = "&" if "?" in path else "?"
        for page in range(1, MAX_PAGES + 1):
            items = self.request(f"{path}{sep}per_page=100&page={page}")
            if not isinstance(items, list):
                raise ValueError("unexpected GitHub collection")
            yield from items
            if len(items) < 100:
                return
        raise ValueError("GitHub collection exceeds safe scan limit")


def get_number(event, payload, manual):
    if event == "workflow_dispatch":
        if not re.fullmatch(r"[1-9][0-9]{0,8}", manual):
            raise ValueError("a positive pull request number is required")
        return int(manual)
    if event == "pull_request_target":
        return payload["number"]
    if event == "issue_comment" and payload["issue"].get("pull_request"):
        # Check comment ownership, not the event sender: an authorized moderator
        # deleting another user's evidence must also trigger a re-evaluation.
        comment = payload["comment"]
        if (comment.get("user") or {}).get("id") in TRUSTED_REVIEWERS:
            if payload["action"] != "created" or (comment.get("body") or "").startswith(
                "<!-- simpleoffice-role-review:v1 "
            ):
                return payload["issue"]["number"]
    return None


def pull_head(pr):
    if pr["state"] != "open" or pr["base"]["ref"] != BASE:
        return None
    head = pr["head"]["sha"]
    if not SHA.fullmatch(head):
        raise ValueError("invalid GitHub head SHA")
    return head


def inspect_head(github, number, head):
    # Commit statuses belong to a SHA, not a PR. Never let a successful review
    # of one PR satisfy another open main PR using the same head.
    matching = {
        pr["number"] for pr in github.pages(f"pulls?state=open&base={BASE}")
        if pull_head(pr) == head
    }
    matching.add(number)
    reports = {}
    for candidate in sorted(matching):
        comments = github.pages(f"issues/{candidate}/comments")
        reports[candidate] = evaluate(comments, head)
    return reports


def publish(github, head, state, description, run_url):
    github.request(f"statuses/{head}", {
        "context": STATUS,
        "state": state,
        "description": description,
        "target_url": run_url,
    })


def run(github, number, run_url):
    if type(number) is not int or number < 1:
        raise ValueError("invalid GitHub pull request number")
    head = pull_head(github.request(f"pulls/{number}"))
    if head is None:
        return 0
    publish(github, head, "pending", "Checking authenticated role reviews", run_url)
    try:
        reports = inspect_head(github, number, head)
        if pull_head(github.request(f"pulls/{number}")) != head:
            # Leave this superseded SHA pending; the synchronize event checks the new one.
            return 0
        accepted = {"pass", "not-applicable"}
        summary = [f"### Role review gate for `{head}`", ""]
        approved = True
        for candidate, roles in reports.items():
            summary.append(f"**PR #{candidate}**")
            for role, result in roles.items():
                summary.append(f"- {role}: {result}")
                approved &= result in accepted
            summary.append("")
        if summary_file := os.environ.get("GITHUB_STEP_SUMMARY"):
            with Path(summary_file).open("a", encoding="utf-8") as handle:
                handle.write("\n".join(summary) + "\n")
        publish(
            github, head, "success" if approved else "failure",
            "10/10 roles accepted" if approved else "Missing, invalid or blocking role reviews; see details",
            run_url,
        )
        return 0 if approved else 1
    except Exception:
        publish(github, head, "error", "Role reviews could not be verified", run_url)
        raise


def main():
    if os.environ["GITHUB_REPOSITORY"] != REPO or os.environ["GITHUB_REF"] != f"refs/heads/{BASE}":
        return 0
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    number = get_number(os.environ["GITHUB_EVENT_NAME"], payload, os.environ.get("MANUAL_PR", ""))
    if number is None:
        return 0
    run_url = f"https://github.com/{REPO}/actions/runs/{int(os.environ['GITHUB_RUN_ID'])}"
    return run(Github(os.environ["GH_TOKEN"]), number, run_url)


if __name__ == "__main__":
    sys.exit(main())
