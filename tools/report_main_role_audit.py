"""Read the integrated main-branch review; never publish a commit status."""

import os
import re
import sys
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError

from tools.check_agent_role_reviews import Github, REPO, ROLES, SHA, TRUSTED_REVIEWERS, substantive

ISSUE = 1706
START = "<!-- main-role-audit:start -->"
END = "<!-- main-role-audit:end -->"
ISSUE_URL = f"https://github.com/{REPO}/issues/{ISSUE}"
CANDIDATE = re.compile(
    r"<!-- simpleoffice-main-role:v1 role=([a-z]+) base=([0-9a-f]{40})"
    r" head=([0-9a-f]{40})(?= |$)"
)
RESULT = re.compile(r" result=(pass|not-applicable|improvement|blocked) -->")
TICKETS = re.compile(r"Tickets: (#[1-9][0-9]{0,8})(?: #[1-9][0-9]{0,8}){0,4}")
READY = frozenset({"pass", "not-applicable", "improvement"})


@dataclass(frozen=True)
class Review:
    result: str = "missing"
    number: int | None = None
    tickets: tuple[int, ...] = ()


def audit_range(body):
    """Read only the two immutable SHAs inside the single maintained table."""
    if body.count(START) != 1 or body.count(END) != 1:
        raise ValueError("Prüfbereich fehlt oder ist mehrdeutig.")
    _, marker, tail = body.partition(START)
    block, ending, _ = tail.partition(END)
    if not marker or not ending:
        raise ValueError("Prüfbereich ist nicht abgeschlossen.")
    rows = []
    for field in ("Basis", "Prüfziel"):
        values = re.findall(r"^\| " + field + r" \| ([^\r\n]*)$", block, re.MULTILINE)
        if len(values) != 1 or not (value := re.fullmatch(r"`([a-f0-9]{40})`[^|\r\n]*\|[ \t]*", values[0])):
            raise ValueError("Basis oder Prüfziel fehlt oder ist mehrdeutig.")
        rows.append(value.group(1))
    if rows[0] == rows[1]:
        raise ValueError("Basis und Prüfziel sind gleich; kein neuer Prüfbereich.")
    return tuple(rows)


def _review(lines, match, item):
    marker = RESULT.fullmatch(lines[0][match.end():])
    number = item["id"]
    created_at = item.get("created_at")
    evidence = [line[7:] for line in lines[1:] if line.startswith("Beleg: ")]
    findings = [line[8:] for line in lines[1:] if line.startswith("Befund: ")]
    if (marker is None or not created_at or item.get("updated_at") != created_at
            or len(evidence) != 1 or len(findings) != 1
            or not substantive(evidence[0]) or not substantive(findings[0])):
        return Review("invalid", number)
    result = marker.group(1)
    ticket_lines = [line for line in lines[1:] if line.startswith("Tickets:")]
    ticket_ids = ()
    if len(ticket_lines) == 1 and TICKETS.fullmatch(ticket_lines[0]):
        ticket_ids = tuple(dict.fromkeys(int(n) for n in re.findall(r"#([0-9]+)", ticket_lines[0])))
    if result == "improvement" and (not ticket_ids or ISSUE in ticket_ids):
        return Review("invalid", number)
    return Review(result, number, ticket_ids if result in {"blocked", "improvement"} else ())


def evaluate(comments, base, head, ticket_exists):
    latest = {}
    for item in comments:
        user = item.get("user") or {}
        comment_id = item.get("id")
        if user.get("id") not in TRUSTED_REVIEWERS or type(comment_id) is not int or comment_id < 1:
            continue
        lines = (item.get("body") or "").splitlines()
        match = CANDIDATE.match(lines[0]) if lines else None
        if not match:
            continue
        role, comment_base, comment_head = match.groups()
        if role not in ROLES or (comment_base, comment_head) != (base, head):
            continue
        if role not in latest or comment_id > latest[role].number:
            latest[role] = _review(lines, match, item)
    for role, item in latest.items():
        if item.result == "improvement" and not all(ticket_exists(n) for n in item.tickets):
            latest[role] = Review("invalid", item.number)
    return {role: latest.get(role, Review()) for role in ROLES}


def _object(github, path):
    value = github.request(path)
    if not isinstance(value, dict):
        raise ValueError("Unerwartete GitHub-Antwort.")
    return value


def _verify_ancestor(github, ancestor, descendant):
    if ancestor == descendant:
        return
    comparison = _object(github, f"compare/{ancestor}...{descendant}?per_page=1")
    if (comparison.get("status") != "ahead" or comparison.get("merge_base_commit", {}).get("sha") != ancestor
            or comparison.get("base_commit", {}).get("sha") != ancestor):
        raise ValueError("Der Prüfbereich gehört nicht zum aktuellen Main-Verlauf.")


def report(github):
    issue = _object(github, f"issues/{ISSUE}")
    base, head = audit_range(issue.get("body") or "")
    current = _object(github, "git/ref/heads/main").get("object", {}).get("sha")
    if not isinstance(current, str) or not SHA.fullmatch(current):
        raise ValueError("Der aktuelle Main-Commit konnte nicht bestätigt werden.")
    _verify_ancestor(github, base, head)
    _verify_ancestor(github, head, current)
    tickets = {}

    def ticket_exists(number):
        if number not in tickets:
            try:
                issue = _object(github, f"issues/{number}")
                tickets[number] = issue.get("number") == number and not issue.get("pull_request")
            except HTTPError as exc:
                if exc.code != 404:
                    raise
                tickets[number] = False
        return tickets[number]

    roles = evaluate(github.pages(f"issues/{ISSUE}/comments"), base, head, ticket_exists)
    if audit_range(_object(github, f"issues/{ISSUE}").get("body") or "") != (base, head):
        raise ValueError("Die laufende Runde wurde inzwischen gewechselt.")
    return base, head, current, roles


def render(base, head, current, roles):
    accepted = sum(row.result in READY for row in roles.values())
    blocked = sum(row.result == "blocked" for row in roles.values())
    invalid = sum(row.result == "invalid" for row in roles.values())
    documented = accepted + blocked
    label = "BLOCKIERT" if blocked else ("OK" if accepted == len(ROLES) else "OFFEN")
    summary = f"**{label}** · **{documented}/{len(ROLES)} dokumentiert** · {accepted} akzeptabel · {blocked} blockiert"
    if invalid:
        summary += f" · {invalid} ungültig"
    result = [
        "# Main-Rollenprüfung (Hinweis, kein Merge- oder Release-Gate)",
        "",
        f"{summary} · [Projektregister]({ISSUE_URL})",
        f"**Prüfbereich:** [{base[:12]} bis {head[:12]}](https://github.com/{REPO}/compare/{base}...{head})",
    ]
    if current != head:
        result.append(f"Main steht bereits auf {current[:12]}. Neuere Commits sind nicht Teil dieses Befunds.")
    result += ["", "| Rolle | Ergebnis | Beleg | Tickets |", "| --- | --- | --- | --- |"]
    labels = {"pass": "OK", "not-applicable": "Nicht betroffen", "improvement": "OK mit Verbesserung",
              "blocked": "Blockiert", "missing": "Offen", "invalid": "Befund nicht gültig"}
    for role, row in roles.items():
        source = f"[Kommentar]({ISSUE_URL}#issuecomment-{row.number})" if row.number else "–"
        refs = " ".join(f"[#{n}](https://github.com/{REPO}/issues/{n})" for n in row.tickets) or "–"
        result.append(f"| {role} | {labels[row.result]} | {source} | {refs} |")
    return "\n".join(result) + "\n"


def main():
    token = os.environ.get("GH_TOKEN")
    if not token:
        print("GH_TOKEN für reinen Lesezugriff fehlt.", file=sys.stderr)
        return 2
    try:
        text = render(*report(Github(token)))
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with Path(summary).open("a", encoding="utf-8") as file:
                file.write(text)
        print(text, end="")
    except (OSError, ValueError, HTTPException) as exc:
        # Do not echo remote payloads, URLs, credentials or issue text.
        print(f"Main-Rollenprüfung konnte keinen Bericht erzeugen ({type(exc).__name__}).", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
