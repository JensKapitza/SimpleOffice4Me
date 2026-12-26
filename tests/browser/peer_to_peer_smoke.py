"""Peer-to-peer browser smoke: connectivity, isolation, permissions and transfers."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from browser_artifacts import make_html_snapshot_writer
from page_crawl import same_primary_origin
from peer_to_peer_safety import (
    validate_identity_form_destination,
    validate_identity_mutation_targets,
    validate_same_origin_target,
    validate_testnet_peer_targets,
)

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:8080").rstrip("/")
PEER_BASE_URL = os.environ.get("PEER_BASE_URL", "").rstrip("/")
PEER_TO_PEER = bool(PEER_BASE_URL)
PEER_A_DOCKER_URL = os.environ.get("BROWSER_PEER_A_DOCKER_URL", "http://peer-a:8080").rstrip("/")
PEER_B_DOCKER_URL = os.environ.get("BROWSER_PEER_B_DOCKER_URL", "http://peer-b:8080").rstrip("/")
PEER_A_DOCKER_IP = os.environ.get("BROWSER_PEER_A_IP", "").strip()
PEER_B_DOCKER_IP = os.environ.get("BROWSER_PEER_B_IP", "").strip()
PEER_LINK_TOKEN = os.environ.get("BROWSER_PEER_LINK_TOKEN", "").strip()
# Shared server token for the testnet peers' own federation identity (no env
# config inside the app containers: the identity is stored per peer via the
# admin UI below, exactly like a production admin would configure it).
SHARED_SERVER_TOKEN = os.environ.get("BROWSER_PEER_SHARED_TOKEN", "").strip()
ALLOW_IDENTITY_MUTATION = (
    os.environ.get("BROWSER_PEER_ALLOW_IDENTITY_MUTATION", "").strip() == "1"
)
if PEER_TO_PEER:
    if not PEER_LINK_TOKEN or not SHARED_SERVER_TOKEN:
        raise RuntimeError("P2P smoke requires separate explicit link and shared server tokens.")
    if SHARED_SERVER_TOKEN == PEER_LINK_TOKEN:
        raise RuntimeError(
            "BROWSER_PEER_SHARED_TOKEN must differ from BROWSER_PEER_LINK_TOKEN."
        )
OUTPUT_DIR = Path(os.environ.get("BROWSER_SCREENSHOT_DIR", "test-results/browser"))
DOWNLOAD_DIR = OUTPUT_DIR / "downloads"
FIXTURE_DIR = OUTPUT_DIR / "fixtures"
PEER_USERNAME = os.environ.get("BROWSER_PEER_TEST_USERNAME", "browser-peer-admin")
PASSWORD = os.environ.get("BROWSER_TEST_PASSWORD", "Browser-Test-2026!")
RUN_ID = re.sub(r"[^A-Za-z0-9_.-]+", "-", os.environ.get("GITHUB_RUN_ID", "local"))[:80] or "local"
write_html_snapshot = make_html_snapshot_writer(OUTPUT_DIR)


def compact(value: str) -> str:
    return " ".join((value or "").split())


def same_origin(url: str) -> bool:
    return same_primary_origin(url, BASE_URL) or (
        bool(PEER_BASE_URL) and same_primary_origin(url, PEER_BASE_URL)
    )


def attach_peer_diagnostics(
    page,
    label: str,
    summary: dict[str, object],
) -> None:
    console_errors: list[dict[str, str]] = summary["console_errors"]  # type: ignore[assignment]
    page_errors: list[dict[str, str]] = summary["page_errors"]  # type: ignore[assignment]
    server_errors: list[dict[str, object]] = summary["server_errors"]  # type: ignore[assignment]

    def record_console(message) -> None:
        if message.type == "error":
            console_errors.append(
                {"browser": label, "url": page.url, "text": message.text}
            )

    def record_page_error(error) -> None:
        page_errors.append(
            {"browser": label, "url": page.url, "text": str(error)}
        )

    def record_response(response) -> None:
        if same_origin(response.url) and response.status >= 500:
            server_errors.append(
                {
                    "browser": label,
                    "url": response.url,
                    "status": response.status,
                    "page": page.url,
                }
            )

    page.on("console", record_console)
    page.on("pageerror", record_page_error)
    page.on("response", record_response)


def register_and_login(page, base_url: str, username: str) -> None:
    # This smoke uses German accessible labels throughout its workflow.
    response = page.goto(f"{base_url}/auth/login", wait_until="domcontentloaded")
    if response is None or response.status >= 400:
        status = response.status if response else "no-response"
        raise RuntimeError(f"Anmeldeseite nicht erreichbar: {status}")
    validate_same_origin_target(base_url=base_url, target_url=page.url)
    if page.locator("html").get_attribute("lang") != "de":
        with page.expect_navigation(wait_until="domcontentloaded"):
            page.locator('form[action="/auth/language"] button[name="language"][value="de"]').click()
    if page.locator("html").get_attribute("lang") != "de":
        raise AssertionError("Expected German after the explicit language selection")
    validate_same_origin_target(base_url=base_url, target_url=page.url)
    response = page.goto(
        f"{base_url}/auth/register", wait_until="domcontentloaded"
    )
    if response is None or response.status >= 400:
        status = response.status if response else "no-response"
        raise RuntimeError(f"Registrierungsseite nicht erreichbar: {status}")
    validate_same_origin_target(base_url=base_url, target_url=page.url)
    register_form = page.locator("form").filter(has=page.locator("#username")).filter(
        has=page.locator("#password")
    )
    if register_form.count() != 1:
        raise RuntimeError("Expected exactly one local registration form")
    validate_same_origin_target(
        base_url=base_url,
        target_url=register_form.evaluate("element => element.action"),
    )
    register_form.locator("#username").fill(username)
    register_form.locator("#password").fill(PASSWORD)
    page.get_by_role(
        "button", name="Lokales Konto erstellen", exact=True
    ).click()
    page.wait_for_url("**/auth/login")
    validate_same_origin_target(base_url=base_url, target_url=page.url)
    login_form = page.locator("form").filter(has=page.locator("#username")).filter(
        has=page.locator("#password")
    )
    if login_form.count() != 1:
        raise RuntimeError("Expected exactly one local login form")
    validate_same_origin_target(
        base_url=base_url,
        target_url=login_form.evaluate("element => element.action"),
    )
    login_form.locator("#username").fill(username)
    login_form.locator("#password").fill(PASSWORD)
    page.get_by_role("button", name="Anmelden", exact=True).click()
    page.wait_for_load_state("domcontentloaded")
    if "/auth/login" in page.url:
        raise RuntimeError(f"Anmeldung für {username} ist fehlgeschlagen.")
    page.wait_for_selector("nav[aria-label='Hauptnavigation']")


def configure_peer(
    page,
    *,
    base_url: str,
    peer_id: str,
    peer_label: str,
    peer_docker_url: str,
    peer_token: str,
    allow_documents: bool = False,
    probe_connection: bool = True,
) -> None:
    response = page.goto(
        f"{base_url}/admin/federation?view=peers", wait_until="domcontentloaded"
    )
    if response is None or response.status >= 400:
        status = response.status if response else "no-response"
        raise RuntimeError(f"Federation-Seite nicht erreichbar: {status}")
    validate_same_origin_target(base_url=base_url, target_url=page.url)

    form = page.locator("form").filter(
        has=page.locator("input[name='peer_id']")
    ).filter(
        has=page.locator("input[name='base_url']")
    ).first
    validate_same_origin_target(
        base_url=base_url,
        target_url=form.evaluate("element => element.action"),
    )
    form.locator("input[name='peer_id']").fill(peer_id)
    form.locator("input[name='label']").fill(peer_label)
    form.locator("input[name='base_url']").fill(peer_docker_url)
    form.locator("input[name='token']").fill(peer_token)
    for field in ("documents_send", "documents_receive", "documents_seed"):
        control = form.locator(f"input[name='{field}']")
        if control.is_checked() != allow_documents:
            control.set_checked(allow_documents)
    advanced_policy = form.locator("details").filter(
        has=page.locator("textarea[name='policy_json']")
    ).first
    if advanced_policy.count() and advanced_policy.get_attribute("open") is None:
        advanced_policy.locator("summary").click()
    form.locator("textarea[name='policy_json']").fill(
        json.dumps(
            {
                "documents": {
                    "send": allow_documents,
                    "receive": allow_documents,
                    "seed": allow_documents,
                },
                "chat": {"send": True, "receive": True},
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    )
    enabled = form.locator("input[name='enabled']")
    if not enabled.is_checked():
        enabled.check()
    button = form.get_by_role("button", name="Peer speichern", exact=True)
    with page.expect_navigation(wait_until="domcontentloaded") as navigation:
        button.click()
    response = navigation.value
    feedback = compact(" ".join(page.locator(".alert[role='status']").all_inner_texts()))
    if "Federation-Peer gespeichert." not in feedback:
        status = response.status if response is not None else "no-response"
        raise RuntimeError(
            f"Peer {peer_id} wurde nicht gespeichert (HTTP {status}; "
            f"Rückmeldung: {feedback[:400] or 'keine'})."
        )

    if probe_connection:
        row = page.locator("tr").filter(has_text=peer_id).first
        row.get_by_role(
            "button", name="Verbindung testen", exact=True
        ).click()
        page.wait_for_load_state("domcontentloaded")
        if "Peer erreichbar:" not in page.locator("body").inner_text():
            raise RuntimeError(f"Peer {peer_id} ist nicht erreichbar.")


def set_local_identity(
    page,
    *,
    base_url: str,
    peer_id: str,
    server_token: str,
) -> None:
    validate_identity_mutation_targets(
        base_url=base_url,
        peer_base_url=PEER_BASE_URL,
        shared_token=server_token,
        explicitly_allowed=ALLOW_IDENTITY_MUTATION,
    )
    # Stores the peer's own federation identity (peer ID + shared server
    # token) through the admin UI. Capability probes authenticate with this
    # token, so both testnet peers need the same value before probing.
    response = page.goto(
        f"{base_url}/admin/federation/peer-discovery",
        wait_until="domcontentloaded",
    )
    if response is None or response.status >= 400:
        status = response.status if response else "no-response"
        raise RuntimeError(f"Federation-Seite nicht erreichbar: {status}")
    validate_identity_form_destination(
        base_url=base_url,
        final_url=page.url,
        was_redirected=response.request.redirected_from is not None,
    )
    form = page.locator("form").filter(has=page.locator("#identity-peer-id"))
    if form.count() != 1:
        raise RuntimeError("Expected exactly one own-identity form")
    form_action = form.evaluate("element => element.action")
    validate_identity_form_destination(
        base_url=base_url,
        final_url=form_action,
        was_redirected=False,
    )
    form.locator("#identity-peer-id").fill(peer_id)
    form.locator("#identity-token").fill(server_token)
    button = page.get_by_role(
        "button", name="Identität speichern", exact=True
    )
    with page.expect_response(
        lambda item: item.request.method == "POST"
        and urlparse(item.url).path.endswith("/admin/federation/peer-discovery/identity")
    ) as mutation:
        with page.expect_navigation(wait_until="domcontentloaded") as navigation:
            button.click()
    mutation_response = mutation.value
    response = navigation.value
    feedback = compact(" ".join(page.locator("main .alert[role='status']:visible").all_inner_texts()))
    saved_identity = page.locator("#identity-peer-id")
    saved_peer_id = saved_identity.input_value() if saved_identity.count() == 1 else ""
    if saved_peer_id != peer_id or "Eigene Federation-Identität gespeichert." not in feedback:
        post_status = mutation_response.status if mutation_response is not None else "no-response"
        status = response.status if response is not None else "no-response"
        final_path = urlparse(page.url).path
        raise RuntimeError(
            f"Identität {peer_id} wurde nicht bestätigt (POST HTTP {post_status}; "
            f"Weiterleitung HTTP {status} auf {final_path}; "
            f"gespeicherte Peer-ID stimmt: {saved_peer_id == peer_id}; "
            f"sichtbare Rückmeldung: {feedback[:400] or 'keine'})."
        )


def set_network_private_targets(page, *, base_url: str) -> None:
    # LAN/VPN/loopback discovery is always allowed; the former opt-in
    # checkboxes were removed. The testnet peers talk over private docker
    # addresses, so verify the page states the automatic permission.
    response = page.goto(
        f"{base_url}/admin/federation/peer-discovery",
        wait_until="domcontentloaded",
    )
    if response is None or response.status >= 400:
        status = response.status if response else "no-response"
        raise RuntimeError(f"Federation-Seite nicht erreichbar: {status}")
    if page.locator("#network-allow-private, #network-allow-loopback").count():
        raise RuntimeError(
            "Unerwartete Opt-in-Checkbox: LAN/VPN/Loopback-Discovery ist immer erlaubt."
        )
    hint = page.get_by_text(re.compile("automatisch erlaubt|enabled automatically"))
    if not hint.count():
        raise RuntimeError("Hinweis auf automatisches LAN/VPN-Discovery fehlt.")


def record_p2p_check(
    summary: dict[str, object],
    name: str,
    ok: bool,
    detail: str = "",
) -> None:
    checks: list[dict[str, object]] = summary["peer_to_peer"]["checks"]  # type: ignore[index,assignment]
    checks.append({"name": name, "ok": ok, "detail": detail})


def verify_mutual_network_probe(
    requester_page,
    target_page,
    *,
    requester_base: str,
    target_peer_id: str,
    requester_peer_id: str,
    check_name: str,
    summary: dict[str, object],
    failures: list[str],
) -> None:
    requester_page.goto(
        f"{requester_base}/admin/federation?view=peers", wait_until="domcontentloaded"
    )
    row = requester_page.locator("tr").filter(has_text=target_peer_id).first
    row.get_by_role("button", name="Ausgehend signiert prüfen", exact=True).click()
    requester_page.wait_for_load_state("domcontentloaded")
    outbound_row = requester_page.locator("tr").filter(has_text=target_peer_id).first
    outbound_text = compact(outbound_row.inner_text())
    outbound_ok = (
        "Ausgehende Prüfung erfolgreich" in requester_page.locator("body").inner_text()
        and "Server → konfigurierte Peer-Adresse: erreichbar" in outbound_text
        and "DNS: ok" in outbound_text
        and "TCP: ok" in outbound_text
        and "HTTP: 200" in outbound_text
        and "Auth: ok" in outbound_text
    )
    record_p2p_check(summary, f"{check_name}_outbound", outbound_ok, outbound_text)
    if not outbound_ok:
        failures.append(f"Mutual diagnostic outbound probe failed for {requester_peer_id} -> {target_peer_id}")

    target_page.goto(
        f"{PEER_BASE_URL if target_peer_id == 'peer-b' else BASE_URL}/admin/federation?view=peers",
        wait_until="domcontentloaded",
    )
    inbound_row = target_page.locator("tr").filter(has_text=requester_peer_id).first
    inbound_text = compact(inbound_row.inner_text())
    inbound_ok = (
        "Eingehende authentifizierte Anfrage von Peer → Server (kein aktiver Rücktest): erreichbar"
        in inbound_text
        and "Auth: ok" in inbound_text
    )
    record_p2p_check(summary, f"{check_name}_inbound", inbound_ok, inbound_text)
    if not inbound_ok:
        failures.append(f"Authenticated inbound diagnostic was not recorded by {target_peer_id}")


def run_peer_to_peer(
    page_a,
    browser,
    summary: dict[str, object],
    failures: list[str],
) -> None:
    if not PEER_TO_PEER:
        return

    validate_testnet_peer_targets(
        peer_a_url=PEER_A_DOCKER_URL,
        peer_b_url=PEER_B_DOCKER_URL,
        peer_a_ip=PEER_A_DOCKER_IP,
        peer_b_ip=PEER_B_DOCKER_IP,
        link_token=PEER_LINK_TOKEN,
    )
    validate_identity_mutation_targets(
        base_url=BASE_URL,
        peer_base_url=PEER_BASE_URL,
        shared_token=SHARED_SERVER_TOKEN,
        explicitly_allowed=ALLOW_IDENTITY_MUTATION,
    )

    title = f"Browser P2P {RUN_ID}"
    message_a = f"Peer A nach Peer B {RUN_ID}"
    message_b = f"Peer B nach Peer A {RUN_ID}"

    chat_filename = f"p2p-browser-{RUN_ID}.txt"
    chat_payload = (
        "SimpleOffice4Me peer-to-peer browser test\n"
        f"run={RUN_ID}\n"
        "direction=peer-a-to-peer-b\n"
    ).encode("utf-8")
    chat_fixture = FIXTURE_DIR / chat_filename
    chat_fixture.write_bytes(chat_payload)
    chat_sha256 = hashlib.sha256(chat_payload).hexdigest()

    peer_b_filename = f"peer-b-only-{RUN_ID}.bin"
    peer_b_seed = hashlib.sha256(
        f"simpleoffice-p2p-peer-b:{RUN_ID}".encode("utf-8")
    ).digest()
    peer_b_payload = bytearray(
        (
            "SimpleOffice4Me peer B exclusive federation payload\n"
            f"run={RUN_ID}\n"
        ).encode("utf-8")
    )
    counter = 0
    while len(peer_b_payload) < 256 * 1024:
        peer_b_payload.extend(
            hashlib.sha256(
                peer_b_seed + counter.to_bytes(4, "big")
            ).digest()
        )
        counter += 1
    peer_b_fixture = FIXTURE_DIR / peer_b_filename
    peer_b_fixture.write_bytes(bytes(peer_b_payload))
    peer_b_sha256 = hashlib.sha256(peer_b_payload).hexdigest()

    peer_summary: dict[str, object] = summary["peer_to_peer"]  # type: ignore[assignment]
    peer_summary.update(
        {
            "chat_title": title,
            "chat_fixture": chat_filename,
            "chat_fixture_sha256": chat_sha256,
            "peer_b_fixture": peer_b_filename,
            "peer_b_fixture_sha256": peer_b_sha256,
        }
    )

    context_b = browser.new_context(
        viewport={"width": 1440, "height": 1000},
        locale="de-DE",
        timezone_id="Europe/Berlin",
        reduced_motion="reduce",
        accept_downloads=True,
    )
    page_b = context_b.new_page()
    page_b.set_default_timeout(20_000)
    attach_peer_diagnostics(page_b, "peer-b", summary)

    try:
        register_and_login(page_b, PEER_BASE_URL, PEER_USERNAME)
        set_local_identity(
            page_a,
            base_url=BASE_URL,
            peer_id="peer-a",
            server_token=SHARED_SERVER_TOKEN,
        )
        set_local_identity(
            page_b,
            base_url=PEER_BASE_URL,
            peer_id="peer-b",
            server_token=SHARED_SERVER_TOKEN,
        )
        set_network_private_targets(page_a, base_url=BASE_URL)
        set_network_private_targets(page_b, base_url=PEER_BASE_URL)
        configure_peer(
            page_a,
            base_url=BASE_URL,
            peer_id="peer-b",
            peer_label="Browser Peer B",
            peer_docker_url=PEER_B_DOCKER_URL,
            peer_token=PEER_LINK_TOKEN,
            allow_documents=False,
            probe_connection=False,
        )
        configure_peer(
            page_b,
            base_url=PEER_BASE_URL,
            peer_id="peer-a",
            peer_label="Browser Peer A",
            peer_docker_url=PEER_A_DOCKER_URL,
            peer_token=PEER_LINK_TOKEN,
            allow_documents=False,
            probe_connection=False,
        )
        page_a.goto(
            f"{BASE_URL}/admin/federation?view=peers",
            wait_until="domcontentloaded",
        )
        peer_b_row = page_a.locator("tr").filter(has_text="peer-b").first
        desktop_viewport = page_a.viewport_size
        try:
            for width in (320, 390):
                page_a.set_viewport_size({"width": width, "height": 844})
                if not peer_b_row.evaluate("""row => {
                    const list = row.closest('.federation-peer-list');
                    const bounds = list.getBoundingClientRect();
                    const cells = [...row.cells].map(cell => cell.getBoundingClientRect());
                    return list.scrollWidth <= list.clientWidth + 1 &&
                        cells.every((cell, i) => !i || cell.top >= cells[i - 1].bottom - 1) &&
                        [...row.querySelectorAll('button, a')].filter(e => e.getClientRects().length)
                            .every(e => {
                                const rect = e.getBoundingClientRect();
                                return rect.left >= bounds.left - 1 && rect.right <= bounds.right + 1;
                            });
                }"""):
                    raise RuntimeError(f"Peer controls overflow the mobile list at {width}px")
                priority = peer_b_row.get_by_role("spinbutton", name=re.compile(r"^Server-Priorität"))
                label = peer_b_row.locator("label").filter(has_text="Server-Priorität")
                if not priority.is_visible() or not label.is_visible():
                    raise RuntimeError(f"Peer priority is not visibly labelled at {width}px")
                if label.get_attribute("for") != priority.get_attribute("id"):
                    raise RuntimeError("The priority label does not identify this peer's input.")
        finally:
            if desktop_viewport:
                page_a.set_viewport_size(desktop_viewport)
        peer_b_row.get_by_role(
            "button", name="Verbindung testen", exact=True
        ).click()
        page_a.wait_for_load_state("domcontentloaded")
        if "Peer erreichbar:" not in page_a.locator("body").inner_text():
            raise RuntimeError("Peer-bound capability probe failed for peer-b.")
        record_p2p_check(
            summary,
            "peer_bound_capability_probe",
            True,
            "peer-a -> peer-b via SOFP-PEER-V1",
        )
        verify_mutual_network_probe(
            page_a, page_b,
            requester_base=BASE_URL,
            target_peer_id="peer-b",
            requester_peer_id="peer-a",
            check_name="peer_a_to_peer_b_dns",
            summary=summary,
            failures=failures,
        )
        verify_mutual_network_probe(
            page_b, page_a,
            requester_base=PEER_BASE_URL,
            target_peer_id="peer-a",
            requester_peer_id="peer-b",
            check_name="peer_b_to_peer_a_dns",
            summary=summary,
            failures=failures,
        )

        if PEER_A_DOCKER_IP and PEER_B_DOCKER_IP:
            configure_peer(
                page_a,
                base_url=BASE_URL,
                peer_id="peer-b",
                peer_label="Browser Peer B",
                peer_docker_url=f"http://{PEER_B_DOCKER_IP}:8080",
                peer_token=PEER_LINK_TOKEN,
                allow_documents=False,
                probe_connection=False,
            )
            verify_mutual_network_probe(
                page_a, page_b,
                requester_base=BASE_URL,
                target_peer_id="peer-b",
                requester_peer_id="peer-a",
                check_name="peer_a_to_peer_b_ip",
                summary=summary,
                failures=failures,
            )
            configure_peer(
                page_b,
                base_url=PEER_BASE_URL,
                peer_id="peer-a",
                peer_label="Browser Peer A",
                peer_docker_url=f"http://{PEER_A_DOCKER_IP}:8080",
                peer_token=PEER_LINK_TOKEN,
                allow_documents=False,
                probe_connection=False,
            )
            verify_mutual_network_probe(
                page_b, page_a,
                requester_base=PEER_BASE_URL,
                target_peer_id="peer-a",
                requester_peer_id="peer-b",
                check_name="peer_b_to_peer_a_ip",
                summary=summary,
                failures=failures,
            )
        else:
            record_p2p_check(
                summary, "direct_ip_diagnostics", False,
                "container IPs were not supplied by the integration workflow",
            )
            failures.append("Container IPs are required for bidirectional direct-IP diagnostics")
        write_html_snapshot(
            page_a, "Federation Peer A", "p2p", summary, failures
        )
        write_html_snapshot(
            page_b, "Federation Peer B", "p2p", summary, failures
        )

        page_a.goto(f"{BASE_URL}/chat", wait_until="domcontentloaded")
        page_a.locator(
            "button[data-bs-target='#new-chat-modal']"
        ).first.click()
        new_chat_modal = page_a.locator("#new-chat-modal")
        new_chat_modal.wait_for(state="visible")
        new_chat_modal.locator("#chat-title").fill(title)
        remote_peer_select = new_chat_modal.locator("#remote-peer")
        remote_details = remote_peer_select.locator(
            "xpath=ancestor::details[1]"
        )
        if remote_details.get_attribute("open") is None:
            remote_details.locator("summary").click()
        remote_peer_select.wait_for(state="visible")
        remote_peer_select.select_option("peer-b")
        new_chat_modal.locator("#remote-users").fill(PEER_USERNAME)
        page_a.get_by_role(
            "button", name="Chat anlegen", exact=True
        ).click()
        page_a.wait_for_url(
            re.compile(r".*/chat/rooms/[0-9a-f-]+$")
        )
        room_a_url = page_a.url
        record_p2p_check(
            summary, "chat_created", True, room_a_url
        )

        page_a.locator("#chat-body").fill(message_a)
        page_a.locator("#chat-files").set_input_files(
            str(chat_fixture)
        )
        private_files = page_a.locator(
            "input[name='private_files']"
        )
        if private_files.is_checked():
            private_files.uncheck()
        page_a.get_by_role(
            "button", name="Senden", exact=True
        ).click()
        page_a.wait_for_load_state("domcontentloaded")
        page_a.get_by_text(message_a, exact=True).wait_for()
        page_a.locator(
            "a[href*='/chat/attachments/']"
        ).filter(has_text=chat_filename).last.wait_for()
        record_p2p_check(
            summary,
            "chat_file_sent_a_to_b",
            True,
            chat_filename,
        )
        write_html_snapshot(
            page_a, "Chat Peer A gesendet", "p2p", summary, failures
        )
        page_a.screenshot(
            path=str(OUTPUT_DIR / "p2p-peer-a-chat.png"),
            full_page=True,
            animations="disabled",
        )

        page_b.goto(
            f"{PEER_BASE_URL}/chat",
            wait_until="domcontentloaded",
        )
        room_link = page_b.locator(
            "a[data-chat-row]"
        ).filter(has_text=title).first
        room_link.wait_for()
        room_link.click()
        page_b.wait_for_load_state("domcontentloaded")
        page_b.get_by_text(message_a, exact=True).wait_for()
        page_b.locator(
            "a[href*='/chat/attachments/']"
        ).filter(has_text=chat_filename).last.wait_for()
        record_p2p_check(
            summary,
            "peers_connected",
            True,
            "peer-a <-> peer-b via peer-bound chat",
        )
        record_p2p_check(
            summary,
            "chat_received_on_b",
            True,
            message_a,
        )

        download_link = page_b.locator(
            "a[href*='/chat/attachments/']"
        ).filter(has_text=chat_filename).last
        with page_b.expect_download() as download_info:
            download_link.click()
        downloaded_path = DOWNLOAD_DIR / f"peer-b-{chat_filename}"
        download_info.value.save_as(str(downloaded_path))
        downloaded_sha256 = hashlib.sha256(
            downloaded_path.read_bytes()
        ).hexdigest()
        peer_summary["browser_download_sha256"] = downloaded_sha256
        if downloaded_sha256 != chat_sha256:
            raise RuntimeError(
                "Browser-Download hat eine abweichende SHA-256."
            )
        record_p2p_check(
            summary,
            "browser_download_verified",
            True,
            downloaded_sha256,
        )

        page_b.locator("#chat-body").fill(message_b)
        page_b.get_by_role(
            "button", name="Senden", exact=True
        ).click()
        page_b.wait_for_load_state("domcontentloaded")
        page_b.get_by_text(message_b, exact=True).wait_for()
        record_p2p_check(
            summary,
            "chat_reply_sent_b_to_a",
            True,
            message_b,
        )
        write_html_snapshot(
            page_b,
            "Chat Peer B empfangen und geantwortet",
            "p2p",
            summary,
            failures,
        )
        page_b.screenshot(
            path=str(OUTPUT_DIR / "p2p-peer-b-chat.png"),
            full_page=True,
            animations="disabled",
        )

        page_a.goto(room_a_url, wait_until="domcontentloaded")
        page_a.get_by_text(message_b, exact=True).wait_for()
        record_p2p_check(
            summary,
            "chat_reply_received_on_a",
            True,
            message_b,
        )

        page_b.goto(
            f"{PEER_BASE_URL}/documents/",
            wait_until="domcontentloaded",
        )
        upload_form = page_b.locator("form").filter(
            has=page_b.locator(
                "input[type='file'][name='files']"
            )
        ).first
        archive = upload_form.locator("input[name='archive']")
        if archive.count() and archive.is_checked():
            archive.uncheck()
        upload_form.locator(
            "input[type='file'][name='files']"
        ).set_input_files(str(peer_b_fixture))
        with page_b.expect_response(
            lambda reply: reply.request.method == "POST"
            and reply.url.endswith("/documents/upload"),
            timeout=60000,
        ) as upload_reply:
            upload_form.get_by_role(
                "button", name="Vollständig importieren", exact=True,
            ).click()
        confirmed = upload_reply.value
        if not confirmed.ok:
            raise RuntimeError(f"Peer B upload was not confirmed (HTTP {confirmed.status})")
        # A document navigation can release the POST response body in Chromium.
        # The authenticated receipt below is the persistence confirmation.
        # No manual reload: an accepted file must appear in the freshly
        # rendered list before Quick Search and peer isolation are exercised.
        imported = page_b.locator(".document-tree summary").get_by_text(peer_b_filename, exact=True)
        imported.wait_for(state="attached", timeout=60000)
        imported.evaluate("""element => {
          for (let folder = element.closest('.document-tree-folder'); folder;
               folder = folder.parentElement.closest('.document-tree-folder')) folder.open = true;
        }""")
        imported.wait_for(state="visible", timeout=60000)
        page_b.locator("#main-content .alert-info").filter(
            has_text="vollständig und hashbasiert importiert",
        ).first.wait_for(timeout=60000)
        quick_search = page_b.locator("input[name='quick']")
        quick_search.fill(peer_b_filename)
        page_b.get_by_role(
            "button", name="Finden", exact=True
        ).click()
        page_b.wait_for_load_state("domcontentloaded")
        page_b.get_by_text(
            peer_b_filename, exact=False
        ).first.wait_for()
        record_p2p_check(
            summary,
            "peer_b_document_uploaded",
            True,
            f"{peer_b_filename} sha256={peer_b_sha256}",
        )
        write_html_snapshot(
            page_b,
            "Dokumentupload nur Peer B",
            "p2p",
            summary,
            failures,
        )

        page_a.goto(
            f"{BASE_URL}/admin/federation?view=peers",
            wait_until="domcontentloaded",
        )
        page_a.locator("tr").filter(has_text="peer-b").first.get_by_role(
            "button", name="Dateiindex holen", exact=True
        ).click()
        page_a.wait_for_load_state("domcontentloaded")
        page_a.goto(
            f"{BASE_URL}/admin/federation?view=files",
            wait_until="domcontentloaded",
        )
        remote_section = page_a.locator("#remote-files")
        if remote_section.get_by_text(peer_b_filename, exact=False).count():
            raise RuntimeError(
                "Peer B document was exposed without explicit document permissions."
            )
        record_p2p_check(
            summary,
            "unshared_document_not_visible",
            True,
            peer_b_filename,
        )

        # Chat connectivity alone must not enable document exchange.
        configure_peer(
            page_a,
            base_url=BASE_URL,
            peer_id="peer-b",
            peer_label="Browser Peer B",
            peer_docker_url=PEER_B_DOCKER_URL,
            peer_token=PEER_LINK_TOKEN,
            allow_documents=True,
        )
        configure_peer(
            page_b,
            base_url=PEER_BASE_URL,
            peer_id="peer-a",
            peer_label="Browser Peer A",
            peer_docker_url=PEER_A_DOCKER_URL,
            peer_token=PEER_LINK_TOKEN,
            allow_documents=True,
        )

        page_a.goto(
            f"{BASE_URL}/admin/federation?view=peers",
            wait_until="domcontentloaded",
        )
        peer_row = page_a.locator("tr").filter(
            has_text="peer-b"
        ).first
        peer_row.get_by_role(
            "button", name="Dateiindex holen", exact=True
        ).click()
        page_a.wait_for_load_state("domcontentloaded")
        page_a.goto(
            f"{BASE_URL}/admin/federation?view=files",
            wait_until="domcontentloaded",
        )

        remote_section = page_a.locator("#remote-files")
        remote_row = remote_section.locator("tr").filter(
            has_text=peer_b_filename
        ).first
        remote_row.wait_for()
        remote_text = compact(
            remote_row.inner_text()
        ).casefold()
        if peer_b_sha256[:12] not in remote_text:
            raise RuntimeError(
                "Remote-Katalog enthält nicht die erwartete SHA-256."
            )
        record_p2p_check(
            summary,
            "remote_catalog_contains_peer_b_document",
            True,
            f"{peer_b_filename} sha256={peer_b_sha256}",
        )
        remote_row.get_by_role(
            "button", name="Vormerken", exact=True
        ).click()
        page_a.wait_for_load_state("domcontentloaded")
        page_a.goto(
            f"{BASE_URL}/admin/federation?view=transfers",
            wait_until="domcontentloaded",
        )
        page_a.get_by_role(
            "button", name="Queue abarbeiten", exact=True
        ).click()
        page_a.wait_for_load_state("domcontentloaded")

        queue_section = page_a.locator(
            "section.card"
        ).filter(
            has_text="Download-Warteschlange"
        ).first
        queue_row = queue_section.locator("tr").filter(
            has_text=peer_b_filename
        ).first
        queue_row.wait_for()
        queue_text = compact(
            queue_row.inner_text()
        ).casefold()
        if "complete" not in queue_text:
            raise RuntimeError(
                f"Peer-to-Peer-Download ist nicht complete: {queue_text}"
            )
        body_text = page_a.locator("body").inner_text()
        if (
            "Queue-Lauf:" not in body_text
            or "abgeschlossen" not in body_text
        ):
            raise RuntimeError(
                "Download-Pipeline meldet keinen erfolgreichen Abschluss."
            )

        network_event = page_a.locator("tr").filter(
            has_text="scoped_content_blocks_reused"
        ).first
        if network_event.count() != 1:
            raise RuntimeError("Das erfolgreiche V2-Federation-Ereignis fehlt.")
        network_event_text = compact(network_event.text_content() or "")
        network_match = re.search(
            r"network_bytes['\"\s:]+(\d+)",
            network_event_text,
        )
        network_bytes = int(network_match.group(1)) if network_match else 0
        if network_bytes <= 0:
            raise RuntimeError(
                "Der Federation-Download hat keine Netzwerkbytes von Peer B übertragen."
            )
        peer_summary["peer_to_peer_network_bytes"] = network_bytes
        record_p2p_check(
            summary,
            "peer_to_peer_pull_complete",
            True,
            (
                "Peer-B-exklusive Datei über Federation geladen; "
                f"network_bytes={network_bytes}; "
                f"SHA-256-Endprüfung={peer_b_sha256}"
            ),
        )
        write_html_snapshot(
            page_a,
            "Federation P2P Download",
            "p2p",
            summary,
            failures,
        )
        page_a.screenshot(
            path=str(
                OUTPUT_DIR
                / "p2p-peer-a-federation-download.png"
            ),
            full_page=True,
            animations="disabled",
        )
    finally:
        context_b.close()
