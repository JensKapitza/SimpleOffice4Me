"""Exercise one workflow copy notice over two ordinary isolated HTTPS instances."""
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from urllib.error import HTTPError

from tools import smoke_federation_loopback as fixture
from tools.workflow_smoke_timing import wait_for_initial_claim


def _cli(root, tls, arguments):
    checkout = root / "checkout"
    env = {"PATH": os.environ.get("PATH", os.defpath), "PYTHONPATH": str(checkout),
           "HOME": str(root / "home"), "XDG_CONFIG_HOME": str(root / "home" / "config"),
           "XDG_DATA_HOME": str(root / "home" / "data"),
           "SIMPLEOFFICE_DOCUMENT_ROOT": str(root / "documents"),
           "SIMPLEOFFICE_LOG_STDERR_ONLY": "1", "SSL_CERT_FILE": str(tls / "ca.crt")}
    return subprocess.run([sys.executable, *arguments], cwd=checkout, env=env,
                          text=True, capture_output=True, timeout=20)


def _enable(browser, counterpart, *, direction):
    endpoint = "/admin/v3/capabilities"
    browser.page(endpoint, fields={"_csrf_token": browser.csrf(endpoint),
                                   "v3.activity": "1", "v3.automation": "1", "v3.federation": "1", "v3.jobs": "1"})
    trust = fixture.DISCOVERY + "/trust/" + counterpart
    browser.page(trust, fields={"_csrf_token": browser.csrf(fixture.DISCOVERY),
                               "trust_level": "NORMAL", "verification": "VERIFIED_ADMIN"})
    return {"data_classes": {"workflow_notices": {direction: True}}}


def _set_policy(browser, peer, remote, policy):
    admin = fixture.ADMIN
    browser.page(admin + "/peers", fields={
        "_csrf_token": browser.csrf(admin + "?view=peers"), "peer_id": peer, "label": peer,
        "base_url": remote, "enabled": "1", "policy_json": json.dumps(policy),
    })


def _prepare_copy(root, tls, speaker):
    code = """
import os
from pathlib import Path
from app import app
from app.replication_store import ReplicationStore
document = Path(os.environ["SIMPLEOFFICE_DOCUMENT_ROOT"])
actor = %r
with app.app_context():
    store = ReplicationStore(document)
    store.control.mkdir(exist_ok=True)
    (store.control / "notes.json").write_text("synthetic copy data", encoding="utf8")
    destination = document.parent / "backup"
    destination.mkdir()
    target = store.add_target({"label": "Backup", "path": str(destination)}, actor)
    store.add_rule({"label": "Notes", "target_id": target["target_id"], "categories": ["notes"]}, actor)
""" % speaker
    result = _cli(root, tls, ["-c", code])
    assert result.returncode == 0, result.stderr


def _prepare_browser_copy(root, tls, speaker):
    code = """
from io import BytesIO
import os
from pathlib import Path
from app.document_store import DocumentStore
root = Path(os.environ["SIMPLEOFFICE_DOCUMENT_ROOT"])
(root / "synthetic-copies").mkdir()
item = DocumentStore(root).import_upload(
    BytesIO(b"synthetic browser copy"), "synthetic-copy-private.txt", %r,
)
print(item["document_id"])
""" % speaker
    result = _cli(root, tls, ["-c", code])
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()[-1]


def _copy(root, tls, speaker, run_id):
    (root / "documents" / ".simpleoffice-meta" / "notes.json").write_text(run_id, encoding="utf8")
    args = ["-m", "flask", "--app", "app", "run-replications", "--actor", speaker,
            "--notify-account", speaker, "--run-id", run_id]
    result = _cli(root, tls, args)
    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout.splitlines()[-1])
    assert sum(item["copied"] for item in outcome["completed"]) == 1 and not outcome["errors"]
    listed = _cli(root, tls, ["-m", "flask", "--app", "app", "list-workflow-copy-events", "--actor", speaker])
    listed.check_returncode()
    return listed.stdout.splitlines()[0].split()[0]


def _work(root, tls):
    result = _cli(root, tls, ["-m", "tools.v3_job_worker", "--root", str(root / "documents"), "--once"])
    assert result.returncode == 0, result.stderr


def main():
    with TemporaryDirectory(prefix="simpleoffice-workflow-peers-") as folder, ExitStack() as stack:
        root = Path(folder)
        tls = root / "tls"
        tls.mkdir()
        fixture.make_certificates(tls)
        context = ssl.create_default_context(cafile=str(tls / "ca.crt"))
        a, b = fixture.PEERS
        for name in (a, b):
            fixture.initialize(root / name)
        bearer = secrets.token_urlsafe(32)
        src, _ = stack.enter_context(fixture.instance(root / a, a, tls, context, secrets.token_urlsafe(24), bearer))
        destination_server = stack.enter_context(ExitStack())
        destination_password = secrets.token_urlsafe(24)
        dst, destination_port = destination_server.enter_context(
            fixture.instance(root / b, b, tls, context, destination_password, bearer),
        )
        pairing = secrets.token_urlsafe(32)
        fixture.configure_pair(src, dst, a, b, pairing)
        fixture.configure_pair(dst, src, b, a, pairing)
        _set_policy(src, b, dst.origin, _enable(src, b, direction="send"))
        _set_policy(dst, a, src.origin, _enable(dst, a, direction="receive"))

        consent = "/automation-v3/peer-notices"
        try:
            dst.page(consent, fields={"operation": "grant", "peer": a})
        except HTTPError as exc:
            assert exc.code == 403
        else:
            raise AssertionError("CSRF was not enforced")
        page = dst.page(consent, fields={"operation": "grant", "peer": a,
                                        "_csrf_token": dst.csrf("/automation-v3")})
        grant = page.select_one('input[name=grant]')["value"]
        create = "/automation-v3/peer-copy-rule"
        form = src.page("/automation-v3").select_one(f'form[action="{create}"]')
        assert form
        src.submit(form, {"peer": b, "destination": grant, "source": "job", "delay": "0",
                          "deadline": "custom", "deadline_seconds": "75", "zone": "Europe/Berlin"})
        _prepare_copy(root / a, tls, a)
        event_id = _copy(root / a, tls, a, "synthetic-workflow-run")
        assert not json.loads(dst.request("/automation-v3/copy-notices"))["notices"]
        queued = src.page("/automation-v3").select_one('[data-delivery-state="peer_queued"]')
        assert queued
        at = datetime.fromisoformat(queued.find_parent("ul").find_parent("li").select_one("h3 time")["datetime"])
        requested = datetime.fromisoformat(queued.select_one("[data-requested-at]")["datetime"])
        start = datetime.fromisoformat(queued.select_one("[data-window-start]")["datetime"])
        until = datetime.fromisoformat(queued.select_one("[data-window-deadline]")["datetime"])
        assert at == requested == start
        assert "Europe/Berlin" in queued.get_text()
        assert (until - at).total_seconds() == 75
        _work(root / a, tls)
        assert len(src.page("/automation-v3").select('[data-delivery-state="delivered"]')) == 1
        print("simpleoffice_peer_copy_custom_deadline=pass", flush=True)
        args = ["-m", "flask", "--app", "app", "send-workflow-copy-notice",
                "--peer", b, "--destination", grant, "--actor", a, "--event-id", event_id]
        result = _cli(root / a, tls, args)
        result.check_returncode()
        assert result.stdout.splitlines()[-1] == "duplicate"
        target = json.loads(dst.request("/automation-v3/copy-notices"))["notices"]
        assert len(target) == 1 and target[0]["kind"] == "peer"
        assert set(target[0]) == {"id", "kind", "at", "alert_for_ms"}
        assert 0 < target[0]["alert_for_ms"] <= 20_000
        def inbox_identity(rows):
            return [{key: row[key] for key in ("id", "kind", "at")} for row in rows]

        assert not json.loads(src.request("/automation-v3/copy-notices"))["notices"]
        # A verified delivery is not an instruction to create a task.
        task_title = "Kopie prüfen / Review copy"
        def matching_tasks(browser):
            cards = browser.page("/tasks/").select('article[id^="task-"] > div > strong')
            return [card for card in cards if card.get_text(strip=True) == task_title]

        assert not matching_tasks(dst)
        task_form = dst.page("/automation-v3").select_one(
            f'[data-notice-id="{target[0]["id"]}"] form[action="/automation-v3/copy-notices/task"]',
        )
        assert task_form is not None
        for _ in range(2):
            dst.submit(task_form, {"notice_id": target[0]["id"]})
        assert len(matching_tasks(dst)) == 1
        assert not matching_tasks(src)
        initial_task_id = matching_tasks(dst)[0].find_parent("article")["id"]
        initial_notice_id = target[0]["id"]

        # Ensure this exercise includes a genuinely longer window, even around UTC midnight.
        now = datetime.now(timezone.utc)
        zone = "UTC" if now.hour < 23 else "Pacific/Honolulu"
        form = src.page("/automation-v3").select_one(f'form[action="{create}"]')
        src.submit(form, {"peer": b, "destination": grant, "source": "job", "delay": "0",
                          "deadline": "end_of_day", "zone": zone})
        destination_server.close()
        _copy(root / a, tls, a, "synthetic-workflow-run-reconnect")
        _work(root / a, tls)
        offline_page = src.page("/automation-v3")
        offline_row = offline_page.select_one('[data-delivery-state="peer_unreachable"], [data-delivery-state="retry_due"]')
        assert offline_row
        next_attempt = offline_row.select_one("[data-next-attempt]")
        if offline_row["data-delivery-state"] == "peer_unreachable":
            assert next_attempt
            assert datetime.fromisoformat(next_attempt["datetime"]) < datetime.fromisoformat(
                offline_row.select_one("[data-window-deadline]")["datetime"],
            )
        else:
            assert not next_attempt
        dst, _ = destination_server.enter_context(
            fixture.instance(root / b, b, tls, context, destination_password, bearer, port=destination_port),
        )
        time.sleep(5.1)  # Initial durable retry backoff, with the real worker restarted below.
        _work(root / a, tls)
        target = json.loads(dst.request("/automation-v3/copy-notices"))["notices"]
        assert len(target) == 2 and len({row["id"] for row in target}) == 2
        previous = dst.page("/automation-v3").select_one(
            f'[data-notice-id="{initial_notice_id}"] form[action="/automation-v3/copy-notices/task"]',
        )
        assert previous is not None
        dst.submit(previous, {"notice_id": initial_notice_id})
        assert [card.find_parent("article")["id"] for card in matching_tasks(dst)] == [initial_task_id]
        receipt = "/automation-v3/copy-notices/read"
        dst.request(receipt, data=json.dumps({"ids": [target[0]["id"]]}).encode(),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": dst.csrf("/automation-v3")})
        destination_feed = json.loads(dst.request("/automation-v3/copy-notices"))
        assert destination_feed["seen"] == [target[0]["id"]] and inbox_identity(destination_feed["notices"]) == inbox_identity(target)
        assert not json.loads(src.request("/automation-v3/copy-notices")).get("seen")
        source_page = src.page("/automation-v3")
        assert not source_page.select('[data-next-attempt], [data-delivery-state="peer_unreachable"], [data-delivery-state="retry_due"]')
        rows = source_page.select('[data-delivery-state="delivered"]')
        assert len(rows) == 2 and any(": 2" in row.get_text() for row in rows)
        # An offline destination that comes back after the original deadline
        # must not receive a delayed notice, even with a fresh worker process.
        form = source_page.select_one(f'form[action="{create}"]')
        src.submit(form, {"peer": b, "destination": grant, "source": "job", "delay": "0",
                          "deadline": "10", "zone": "UTC"})
        destination_server.close()
        _copy(root / a, tls, a, "synthetic-workflow-run-offline-expired")
        waiting = src.page("/automation-v3").select_one('[data-delivery-state="peer_queued"]')
        assert waiting is not None, "Short-window copy was not queued"
        deadline = datetime.fromisoformat(waiting.select_one("[data-window-deadline]")["datetime"])
        remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
        assert 0 < remaining <= 10, "Unexpected test action window"
        time.sleep(remaining + 1)
        dst, _ = destination_server.enter_context(
            fixture.instance(root / b, b, tls, context, destination_password, bearer, port=destination_port),
        )
        _work(root / a, tls)
        source_page = src.page("/automation-v3")
        missed, = source_page.select('[data-delivery-state="window_missed"]')
        assert ": 1" in missed.get_text(), "Worker did not consume the expired job"
        assert not source_page.select('[data-next-attempt]')
        assert len(source_page.select('[data-delivery-state="delivered"]')) == 2
        assert inbox_identity(json.loads(dst.request("/automation-v3/copy-notices"))["notices"]) == inbox_identity(target)

        form = source_page.select_one(f'form[action="{create}"]')
        src.submit(form, {"peer": b, "destination": grant, "source": "job", "delay": "0",
                          "deadline": "120", "zone": "Europe/Berlin"})
        # The owner pauses one real sending rule. Copies made while paused and
        # old pending attempts must not reappear after pressing Resume.
        _copy(root / a, tls, a, "synthetic-workflow-run-paused-pending")
        source_page = src.page("/automation-v3")
        pause = source_page.select_one('[data-outgoing-copy-rule="job"] form')
        assert pause and pause.select_one('button[name="enabled"]')["value"] == "0"
        src.submit(pause, {"enabled": "0"})
        src.submit(pause, {"enabled": "0"})
        paused = src.page("/automation-v3").select_one('[data-outgoing-rule-status="paused"]')
        assert paused
        edit = paused.find_parent("li").select_one('details form')
        assert edit and edit.select_one('[name="deadline_seconds"]')["value"] == "120"
        revision = edit.select_one('[name="version"]')["value"]
        src.submit(edit, {"version": revision, "delay": "0", "deadline": "custom",
                          "deadline_seconds": "90", "zone": "UTC"})
        paused = src.page("/automation-v3").select_one('[data-outgoing-rule-status="paused"]')
        assert paused
        edit = paused.find_parent("li").select_one('details form')
        assert edit.select_one('[name="deadline_seconds"]')["value"] == "90"
        assert edit.select_one('[name="zone"]')["value"] == "UTC"
        _copy(root / a, tls, a, "synthetic-workflow-run-while-paused")
        resume = paused.find_parent("li").form
        assert resume.select_one('button[name="enabled"]')["value"] == "1"
        src.submit(resume, {"enabled": "1"})
        _work(root / a, tls)
        paused_page = src.page("/automation-v3")
        assert len(paused_page.select('[data-delivery-state="rule_changed"]')) == 1
        assert not paused_page.select('[data-delivery-state="peer_queued"]')
        assert inbox_identity(json.loads(dst.request("/automation-v3/copy-notices"))["notices"]) == inbox_identity(target)
        _copy(root / a, tls, a, "synthetic-workflow-run-after-resume")
        queued = src.page("/automation-v3").select_one('[data-delivery-state="peer_queued"]')
        assert queued
        at = datetime.fromisoformat(queued.find_parent("ul").find_parent("li").select_one("h3 time")["datetime"])
        until = datetime.fromisoformat(queued.select_one("[data-window-deadline]")["datetime"])
        assert (until - at).total_seconds() == 90
        _work(root / a, tls)
        resumed_target = json.loads(dst.request("/automation-v3/copy-notices"))["notices"]
        assert len(resumed_target) == 3
        assert all(item in inbox_identity(resumed_target) for item in inbox_identity(target))
        target = resumed_target
        print("simpleoffice_peer_copy_rule_pause=pass", flush=True)
        print("simpleoffice_peer_copy_rule_timing_edit=pass", flush=True)
        _copy(root / a, tls, a, "synthetic-workflow-run-revoked")
        dst.page(consent, fields={"operation": "revoke", "grant": grant, "_csrf_token": dst.csrf("/automation-v3")})
        _work(root / a, tls)
        assert src.page("/automation-v3").select_one('[data-delivery-state="denied"]')
        assert inbox_identity(json.loads(dst.request("/automation-v3/copy-notices"))["notices"]) == inbox_identity(target)
        # Exercise the actual document UI route too, not just the job event.
        consent_form = dst.page(consent, fields={"operation": "grant", "peer": a,
                                     "_csrf_token": dst.csrf("/automation-v3")})
        manual_grant = consent_form.select_one('input[name=grant]')["value"]
        form = src.page("/automation-v3").select_one(f'form[action="{create}"]')
        src.submit(form, {"peer": b, "destination": manual_grant, "source": "browser", "delay": "0",
                          "deadline": "120", "zone": "Europe/Berlin"})
        doc_id = _prepare_browser_copy(root / a, tls, a)
        detail = src.page(f"/documents/{doc_id}")
        form = detail.select_one(f'form[action="/documents/{doc_id}/copy"]')
        assert form is not None, "Document copy form missing"
        src.submit(form, {"destination_folder": "synthetic-copies", "_csrf_token":
                          detail.select_one('meta[name="csrf-token"]')["content"]})
        copied = root / a / "documents" / "synthetic-copies" / "synthetic-copy-private.txt"
        assert copied.read_bytes() == b"synthetic browser copy"
        assert len(src.page("/automation-v3").select('[data-delivery-state="peer_queued"]')) == 1
        # A second click collides with the existing target; no new action may run.
        src.submit(form, {"destination_folder": "synthetic-copies", "_csrf_token":
                          detail.select_one('meta[name="csrf-token"]')["content"]})
        queued, = src.page("/automation-v3").select('[data-delivery-state="peer_queued"]')
        wait_for_initial_claim(queued)
        for _ in range(2):
            _work(root / a, tls)
            receipts = src.page("/automation-v3").select("[data-delivery-state]")
            states = [row["data-delivery-state"] for row in receipts]
            assert states.count("delivered") == 4, f"Expected four delivered copy notices; states={states}"
        body = dst.request("/automation-v3/copy-notices")
        manual_inbox = json.loads(body)["notices"]
        assert len(manual_inbox) == 4
        previous_ids = {row["id"] for row in target}
        new, = [row for row in manual_inbox if row["id"] not in previous_ids]
        assert new["kind"] == "peer" and set(new) == {"id", "kind", "at", "alert_for_ms"}
        assert doc_id.encode() not in body and b"synthetic-copy-private.txt" not in body
        print("simpleoffice_manual_copy_peer_notice=pass", flush=True)
        print("PASS: real copy triggers durable peer job; paired HTTPS delivery, replay, end-of-day offline recovery, expired offline delivery suppressed, private read receipt, one manual personal task and revoke verified")



if __name__ == "__main__":
    main()
