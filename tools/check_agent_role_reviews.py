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
RECHECK = "/role-review-recheck"
SHA = re.compile(r"[0-9a-f]{40}")
HEADER = re.compile(
    r"<!-- simpleoffice-role-review:v1 role=([a-z]+) head=([0-9a-f]{40})"
    r" result=([a-z-]+) -->"
)
CANDIDATE = re.compile(
    r"<!-- simpleoffice-role-review:v1 role=([a-z]+) head=([0-9a-f]{40})(?= |$)"
)
MAX_PAGES = 30
MAX_MATRIX_HEADS = 256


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
        candidate = CANDIDATE.match(lines[0]) if lines else None
        if not candidate:
            continue
        role, reviewed_head = candidate.groups()
        if role not in ROLES or reviewed_head != head:
            continue
        previous = latest.get(role)
        if previous is not None and previous[0] >= comment_id:
            continue
        marker = HEADER.fullmatch(lines[0])
        result = marker.group(3) if marker else "invalid"
        # Require a fresh comment, never accept an in-place replacement.
        created_at = comment.get("created_at")
        edited = not created_at or comment.get("updated_at") != created_at
        evidence = len(lines) >= 3 and lines[1].removeprefix("Beleg: ")
        finding = len(lines) >= 3 and lines[2].removeprefix("Befund: ")
        if (
            edited
            or result not in {"pass", "not-applicable", "blocked"}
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


def get_number(event, payload):
    if event == "pull_request_target":
        return payload["number"]
    if event == "issue_comment" and payload["issue"].get("pull_request"):
        # Check comment ownership, not the event sender: an authorized moderator
        # deleting another user's evidence must also trigger a re-evaluation.
        comment = payload["comment"]
        if (comment.get("user") or {}).get("id") in TRUSTED_REVIEWERS:
            # Every grouped workflow must recheck the *live* head even if its
            # triggering body is ordinary text or an invalid marker. GitHub's
            # expression comparisons are case-insensitive; do not make a
            # body-based Python filter drop a replacement pending run.
            # evaluate() remains the only evidence parser, unchanged.
            if payload["action"] in {"created", "edited", "deleted"}:
                return payload["issue"]["number"]
    return None


def pull_head(pr):
    if pr["state"] != "open" or pr["base"]["ref"] != BASE:
        return None
    head = pr["head"]["sha"]
    if not SHA.fullmatch(head):
        raise ValueError("invalid GitHub head SHA")
    return head


def matching_pulls(github, head):
    # Commit statuses belong to a SHA, not a PR. Never let a successful review
    # of one PR satisfy another open main PR using the same head.
    return {
        pr["number"] for pr in github.pages(f"pulls?state=open&base={BASE}")
        if pull_head(pr) == head
    }



def affected_heads(github, event, payload):
    if event == "push":
        # A trusted main update to this workflow or checker backfills all
        # open main PRs without trusting a PR branch or executing its code.
        if payload.get("ref") != f"refs/heads/{BASE}" or payload.get("deleted"):
            return []
        heads = {
            head for pr in github.pages(f"pulls?state=open&base={BASE}")
            if (head := pull_head(pr)) is not None
        }
        if len(heads) > MAX_MATRIX_HEADS:
            raise ValueError("too many open main PR heads for one Actions matrix; use per-PR rechecks")
        return sorted(heads)

    number = get_number(event, payload)
    if number is None:
        return []
    if type(number) is not int or number < 1:
        raise ValueError("invalid GitHub pull request number")
    heads = set()
    if event == "pull_request_target":
        pr = payload["pull_request"]
        if pr["base"]["ref"] == BASE:
            heads.add(pr["head"]["sha"])
            if payload["action"] == "synchronize":
                heads.add(payload["before"])

    # Event notifications can arrive out of order. Always include a still-current
    # head as well as affected heads captured in the authenticated event.
    if current := pull_head(github.request(f"pulls/{number}")):
        heads.add(current)
    if any(not SHA.fullmatch(sha) for sha in heads):
        raise ValueError("invalid affected head SHA")
    return sorted(heads)


def publish(github, head, state, description, run_url):
    github.request(f"statuses/{head}", {
        "context": STATUS,
        "state": state,
        "description": description,
        "target_url": run_url,
    })


def run(github, head, run_url):
    if not SHA.fullmatch(head):
        raise ValueError("invalid status head SHA")
    try:
        publish(github, head, "pending", "Checking authenticated role reviews", run_url)
        # Membership can change while comments are fetched. Do not approve a
        # stale membership snapshot; the SHA-level lock serializes publishers.
        for _attempt in range(2):
            matching = matching_pulls(github, head)
            reports = {
                number: evaluate(github.pages(f"issues/{number}/comments"), head)
                for number in sorted(matching)
            }
            if matching_pulls(github, head) == matching:
                break
        else:
            raise ValueError("open pull requests changed during role review check")

        if not reports:
            # Invalidate old approval when the final PR closes or changes head.
            publish(github, head, "failure", "No open main PR currently uses this head", run_url)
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
        # The PR verdict belongs to this head's commit status. A successful
        # report of a blocked PR is not a failure of the main-branch workflow.
        return 0
    except Exception:
        try:
            publish(github, head, "error", "Role reviews could not be verified", run_url)
        except Exception as status_error:
            print(f"Could not publish role review error: {type(status_error).__name__}", file=sys.stderr)
        raise


def main():
    if os.environ["GITHUB_REPOSITORY"] != REPO or os.environ["GITHUB_REF"] != f"refs/heads/{BASE}":
        return 0
    github = Github(os.environ["GH_TOKEN"])
    if sys.argv[1:] == ["select-heads"]:
        payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        heads = affected_heads(
            github, os.environ["GITHUB_EVENT_NAME"], payload,
        )
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as handle:
            handle.write(f"heads={json.dumps(heads)}\n")
        return 0
    if sys.argv[1:] != ["publish"]:
        raise ValueError("expected select-heads or publish")
    run_url = f"https://github.com/{REPO}/actions/runs/{int(os.environ['GITHUB_RUN_ID'])}"
    return run(github, os.environ["REVIEW_HEAD"], run_url)


if __name__ == "__main__":
    sys.exit(main())
