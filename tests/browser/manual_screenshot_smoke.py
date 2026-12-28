#!/usr/bin/env python3
"""Manual Playwright smoke test for SimpleOffice4Me.

The test creates the first local admin through the real registration form,
logs in, inventories live Flask GET routes, crawls reachable internal pages,
stores full-page screenshots and writes a machine-readable summary.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect, sync_playwright

from browser_artifacts import make_html_snapshot_writer, slug
from layout_checks import check_readable_layout
from mcp_smoke import run_mcp_smoke
from litellm_smoke import run_litellm_smoke
from quick_search_collection_smoke import probe_quick_search_collection
from peer_to_peer_smoke import record_p2p_check, run_peer_to_peer
from page_crawl import (
    CrawlFrontier,
    MAX_QUERY_VARIANTS_PER_PATH,
    browser_page_candidate,
    canonical_browser_url,
    discover_links,
    font_awesome_asset,
    font_awesome_network_failure,
    font_awesome_stylesheet,
    install_navigation_observer,
    load_route_inventory,
    same_primary_origin,
    route_coverage_failures,
    update_route_coverage,
    write_screenshot_gallery,
    write_tested_url_manifest,
)
from peer_to_peer_safety import (
    validate_local_browser_target,
    validate_same_origin_target,
)


BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:8080").rstrip("/")
PEER_BASE_URL = os.environ.get("PEER_BASE_URL", "").rstrip("/")
PEER_TO_PEER = bool(PEER_BASE_URL)
PEER_A_DOCKER_URL = os.environ.get(
    "BROWSER_PEER_A_DOCKER_URL", "http://peer-a:8080"
).rstrip("/")
PEER_B_DOCKER_URL = os.environ.get(
    "BROWSER_PEER_B_DOCKER_URL", "http://peer-b:8080"
).rstrip("/")
PEER_A_TOKEN = os.environ.get("BROWSER_PEER_A_TOKEN", "browser-peer-a-not-a-secret")
PEER_B_TOKEN = os.environ.get("BROWSER_PEER_B_TOKEN", "browser-peer-b-not-a-secret")
FONT_AWESOME_OFF = os.environ.get("BROWSER_FONT_AWESOME_OFF", "0") == "1"
SCOPE = os.environ.get("BROWSER_SCREENSHOT_SCOPE", "all-pages").strip().lower()
ROUTE_INVENTORY_PATH = Path(os.environ.get("BROWSER_ROUTE_INVENTORY", "test-results/browser/route-inventory.json"))
MAX_PAGES = max(1, int(os.environ.get("BROWSER_MAX_PAGES", "2500")))
FAIL_ON_CONSOLE_ERRORS = os.environ.get(
    "BROWSER_FAIL_ON_CONSOLE_ERRORS", "true"
).strip().lower() in {"1", "true", "yes", "on"}
OUTPUT_DIR = Path(os.environ.get("BROWSER_SCREENSHOT_DIR", "test-results/browser"))
HTML_DIR = OUTPUT_DIR / "html"
write_html_snapshot = make_html_snapshot_writer(OUTPUT_DIR)
DOWNLOAD_DIR = OUTPUT_DIR / "downloads"
FIXTURE_DIR = OUTPUT_DIR / "fixtures"
USERNAME = os.environ.get("BROWSER_TEST_USERNAME", "browser-test-admin")
PEER_USERNAME = os.environ.get(
    "BROWSER_PEER_TEST_USERNAME", "browser-peer-admin"
)
PASSWORD = os.environ.get("BROWSER_TEST_PASSWORD", "Browser-Test-2026!")
RUN_ID = re.sub(
    r"[^A-Za-z0-9_.-]+",
    "-",
    os.environ.get("GITHUB_RUN_ID", "local"),
)[:80] or "local"

CORE_LABELS = (
    "Übersicht",
    "Projekte",
    "Aufgaben",
    "Chat",
    "Dokumente",
    "Kalender",
    "Kontakte",
    "Federation",
    "Sicherheit",
    "Einstellungen",
    "Administration",
    "Mini Services",
)


def compact(value: str) -> str:
    return " ".join((value or "").split())


def same_origin(url: str) -> bool:
    return same_primary_origin(url, BASE_URL) or (
        bool(PEER_BASE_URL) and same_primary_origin(url, PEER_BASE_URL)
    )



def main() -> int:
    validate_local_browser_target(base_url=BASE_URL)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    HTML_DIR.mkdir(parents=True, exist_ok=True)
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    summary: dict[str, object] = {
        "base_url": BASE_URL,
        "peer_base_url": PEER_BASE_URL,
        "scope": SCOPE,
        "font_awesome_off": FONT_AWESOME_OFF,
        "font_awesome_css_replaced": 0,
        "font_awesome_network_expectation": "positive-interception" if FONT_AWESOME_OFF else "zero-requests",
        "font_awesome_vendor_request_count": 0,
        "primary_browser_request_count": 0,
        "font_awesome_vendor_paths": [],
        "max_pages": MAX_PAGES,
        "max_query_variants_per_path": MAX_QUERY_VARIANTS_PER_PATH,
        "crawl_skipped_query_variants": 0,
        "fail_on_console_errors": FAIL_ON_CONSOLE_ERRORS,
        "pages": [],
        "console_errors": [],
        "page_errors": [],
        "server_errors": [],
        "failures": [],
        "html5": {"doctype": "html5", "snapshots": []},
        "peer_to_peer": {"enabled": PEER_TO_PEER, "checks": []},
        "mcp_ui": {"checks": []},
    }

    frontier = CrawlFrontier(
        summary,
        base_url=BASE_URL,
        max_query_variants=MAX_QUERY_VARIANTS_PER_PATH,
    )

    console_errors: list[dict[str, str]] = summary["console_errors"]  # type: ignore[assignment]
    page_errors: list[dict[str, str]] = summary["page_errors"]  # type: ignore[assignment]
    server_errors: list[dict[str, object]] = summary["server_errors"]  # type: ignore[assignment]
    failures: list[str] = summary["failures"]  # type: ignore[assignment]
    pages: list[dict[str, object]] = summary["pages"]  # type: ignore[assignment]


    css_replaced = 0
    observed_requests = 0
    vendor_requests: list[str] = []

    def record_request(request) -> None:
        nonlocal observed_requests
        observed_requests += 1
        if font_awesome_asset(request.url, BASE_URL):
            vendor_requests.append(urlparse(request.url).path)

    def replace_font_awesome_css(route) -> None:
        nonlocal css_replaced
        css_replaced += 1
        route.fulfill(status=200, content_type="text/css", body="")

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(
                viewport={"width": 1440, "height": 1000},
                locale="de-DE",
                timezone_id="Europe/Berlin",
                reduced_motion="reduce",
                service_workers="block" if FONT_AWESOME_OFF else "allow",
            )
            context.on("request", record_request)
            if FONT_AWESOME_OFF:
                context.route(lambda url: font_awesome_stylesheet(url, BASE_URL), replace_font_awesome_css)
            install_navigation_observer(context)
            page = context.new_page()
            page.set_default_timeout(20_000)

            page.on(
                "console",
                lambda message: console_errors.append(
                    {"url": page.url, "text": message.text}
                )
                if message.type == "error"
                else None,
            )
            page.on(
                "pageerror",
                lambda error: page_errors.append(
                    {"url": page.url, "text": str(error)}
                ),
            )

            def record_response(response) -> None:
                if same_origin(response.url) and response.status >= 500:
                    server_errors.append(
                        {
                            "url": response.url,
                            "status": response.status,
                            "page": page.url,
                        }
                    )

            page.on("response", record_response)

            # The smoke checks below use German labels. First exercise the
            # shared selector on a narrow viewport using the keyboard.
            page.set_viewport_size({"width": 390, "height": 844})
            login_response = page.goto(
                f"{BASE_URL}/auth/login", wait_until="domcontentloaded"
            )
            if login_response is None or login_response.status >= 400:
                status = login_response.status if login_response else "no-response"
                raise RuntimeError(f"Anmeldeseite nicht erreichbar: {status}")
            validate_same_origin_target(base_url=BASE_URL, target_url=page.url)
            language_form = page.locator('form[action="/auth/language"]')
            english_button = language_form.locator('button[name="language"][value="en"]')
            german_button = language_form.locator('button[name="language"][value="de"]')
            if page.locator("html").get_attribute("lang") == "de":
                with page.expect_navigation(wait_until="domcontentloaded"):
                    english_button.click()
            if page.locator("html").get_attribute("lang") != "en":
                raise AssertionError("Expected the English login before checking the German choice")
            german_label = " ".join(german_button.inner_text().split())
            if "Deutsch · German" not in german_label:
                raise AssertionError(f"Expected bilingual German label, got {german_label!r}")
            german_button.scroll_into_view_if_needed()
            with page.expect_navigation(wait_until="domcontentloaded"):
                german_button.press("Enter")
            if page.locator("html").get_attribute("lang") != "de":
                raise AssertionError("The explicit language choice did not change the login language")
            english_label = " ".join(english_button.inner_text().split())
            if "English · Englisch" not in english_label:
                raise AssertionError(f"Expected bilingual English label, got {english_label!r}")
            if page.locator("html").evaluate("element => element.scrollWidth") > 390:
                raise AssertionError("The bilingual login language selector causes horizontal overflow")
            validate_same_origin_target(base_url=BASE_URL, target_url=page.url)
            page.set_viewport_size({"width": 1440, "height": 1000})

            register_response = page.goto(
                f"{BASE_URL}/auth/register", wait_until="domcontentloaded"
            )
            if register_response is None or register_response.status >= 400:
                status = register_response.status if register_response else "no-response"
                raise RuntimeError(f"Registrierungsseite nicht erreichbar: {status}")
            validate_same_origin_target(base_url=BASE_URL, target_url=page.url)

            register_form = page.locator("form").filter(
                has=page.locator("#username")
            ).filter(has=page.locator("#password"))
            if register_form.count() != 1:
                raise RuntimeError("Expected exactly one local registration form")
            validate_same_origin_target(
                base_url=BASE_URL,
                target_url=register_form.evaluate("element => element.action"),
            )
            register_form.locator("#username").fill(USERNAME)
            register_form.locator("#password").fill(PASSWORD)
            page.get_by_role("button", name="Lokales Konto erstellen", exact=True).click()
            page.wait_for_url("**/auth/login")

            validate_same_origin_target(base_url=BASE_URL, target_url=page.url)
            login_form = page.locator("form").filter(
                has=page.locator("#username")
            ).filter(has=page.locator("#password"))
            if login_form.count() != 1:
                raise RuntimeError("Expected exactly one local login form")
            validate_same_origin_target(
                base_url=BASE_URL,
                target_url=login_form.evaluate("element => element.action"),
            )
            login_form.locator("#username").fill(USERNAME)
            login_form.locator("#password").fill(PASSWORD)
            page.get_by_role("button", name="Anmelden", exact=True).click()
            page.wait_for_load_state("domcontentloaded")
            if "/auth/login" in page.url:
                raise RuntimeError("Anmeldung des Browser-Testbenutzers ist fehlgeschlagen.")

            page.wait_for_selector("nav[aria-label='Hauptnavigation']")
            current_view = f"{BASE_URL}/documents/?language-check=1"
            page.goto(current_view, wait_until="domcontentloaded")
            langform = page.locator("form[data-interface-language-change]")
            for code, button_text in (("en", "Übernehmen"), ("de", "Apply")):
                langform.locator('select[name="language"]').select_option(code)
                with page.expect_navigation(wait_until="domcontentloaded"):
                    langform.get_by_role("button", name=button_text, exact=True).press("Enter")
                if page.url != current_view or page.locator("html").get_attribute("lang") != code:
                    raise AssertionError("Language switch did not reload the same URL with the selected language")

            activity_id = os.environ.get("BROWSER_ACTIVITY_FIXTURE_ID", "")
            if activity_id:
                activity_url = f"{BASE_URL}/documents/projects/{activity_id}/activity"
                page.set_viewport_size({"width": 320, "height": 700})
                page.goto(activity_url, wait_until="domcontentloaded")
                expect(page).to_have_url(activity_url)
                for title, label in (("Browser fixture issue", "Issue"), ("Browser fixture wiki", "Wiki")):
                    row = page.locator(".project-activity-row").filter(has_text=title)
                    expect(row.locator("[data-activity-kind]")).to_be_visible()
                    expect(row.locator("[data-activity-kind]")).to_have_text(label)
                    expect(row.get_by_role("link", name="Öffnen")).to_be_visible()
                write_html_snapshot(page, "Project activity fixture", "fixture", summary, failures)
                frontier.enqueue({"href": activity_url, "label": "Project activity fixture", "source": "fixture"})

                details_url = f"{BASE_URL}/documents/projects/{activity_id}"
                page.goto(details_url, wait_until="domcontentloaded")
                expect(page).to_have_url(details_url)
                for section_id, label in (("akte", "Projektakte"), ("abrechnung", "Zeitgruppen")):
                    section = page.locator(f"details#{section_id}")
                    toggle = section.locator("summary")
                    expect(toggle).to_contain_text(label)
                    expect(toggle).to_have_css("display", "list-item")
                    assert not section.evaluate("node => node.open")
                    toggle.focus()
                    page.keyboard.press("Enter")
                    assert section.evaluate("node => node.open")
                    expect(toggle).to_be_focused()
                    page.keyboard.press("Space")
                    assert not section.evaluate("node => node.open")
                write_html_snapshot(page, "Project native disclosures", "fixture", summary, failures)
                frontier.enqueue({"href": details_url, "label": "Project native disclosures", "source": "fixture"})

            floorplan_id = os.environ.get("BROWSER_FLOORPLAN_FIXTURE_ID", "")
            if floorplan_id:
                # The disposable Site Visit fixture also renders linked QR labels.
                # Configure the same allowed loopback origin through the regular admin form.
                fixture_origin = urlparse(BASE_URL)
                if (fixture_origin.hostname not in {"127.0.0.1", "localhost", "::1"}
                        or fixture_origin.scheme not in {"http", "https"} or fixture_origin.path):
                    raise AssertionError("The floor-plan fixture must use a loopback origin")
                settings_url = f"{BASE_URL}/admin/federation/peer-discovery"
                page.goto(settings_url, wait_until="domcontentloaded")
                validate_same_origin_target(base_url=BASE_URL, target_url=page.url)
                network_form = page.locator('#network-settings form[action="/admin/federation/network/settings"]')
                validate_same_origin_target(
                    base_url=BASE_URL, target_url=network_form.evaluate("form => form.action"),
                )
                server_url = network_form.locator('[name="server_public_url"]')
                server_url.fill(BASE_URL)
                with page.expect_navigation(wait_until="domcontentloaded"):
                    network_form.locator('button[type="submit"]').press("Enter")
                expect(server_url).to_have_value(BASE_URL)

                floorplan_url = f"{BASE_URL}/site-visits/{floorplan_id}"
                page.set_viewport_size({"width": 320, "height": 700})
                page.goto(floorplan_url, wait_until="domcontentloaded")
                expect(page).to_have_url(floorplan_url)
                for name, kind in (("Fixture router", "Router"), ("Fixture host", "Server"),
                                   ("Fixture equipment", "Gerät")):
                    pin = page.get_by_role("button", name=f"{kind}: {name}", exact=True)
                    expect(pin.locator(".site-map-asset-kind")).to_have_text(kind)
                    expect(pin.locator(".site-map-asset-kind")).to_be_visible()
                server_pin = page.get_by_role("button", name="Server: Fixture host", exact=True)
                server_pin.press("Enter")
                expect(page.locator("[data-asset-marker].is-selected")).to_have_attribute(
                    "data-asset-marker", server_pin.get_attribute("data-asset-marker"),
                )
                expect(server_pin.locator(".site-map-asset-name")).to_be_visible()
                expect(page).to_have_url(floorplan_url)
                expect(page.get_by_role("button", name="Barcode scannen", exact=True)).to_be_visible()
                asset_id = server_pin.get_attribute("data-asset-marker")
                qr = page.request.get(f"{floorplan_url}/labels/{asset_id}.svg")
                expect(qr).to_be_ok()
                assert qr.headers.get("content-type", "").split(";", 1)[0] == "image/svg+xml"
                write_html_snapshot(page, "Site visit floor plan fixture", "fixture", summary, failures)
                frontier.enqueue({"href": floorplan_url, "label": "Site visit floor plan fixture", "source": "fixture"})

            # A paused language change must not submit or clear an unsaved receipt.
            page.set_viewport_size({"width": 390, "height": 844})
            receipt_url = f"{BASE_URL}/documents/accounting/receipts?language-guard-smoke=1"
            page.goto(receipt_url, wait_until="load")
            receipt_file = page.locator("#receipt-file")
            receipt_file.set_input_files({
                "name": "language-guard.txt", "mimeType": "text/plain", "buffer": b"synthetic receipt",
            })
            gross = page.locator("#gross")
            gross.fill("24.90")
            toggle = page.locator('button[aria-controls="main-navigation"]')
            toggle.press("Enter")
            langform = page.locator("form[data-interface-language-change]")
            langform.locator('select[name="language"]').select_option("en")
            guard_posts = []

            def record_guard_post(req):
                if req.method == "POST":
                    guard_posts.append(req.url)

            page.on("request", record_guard_post)
            try:
                langform.get_by_role("button", name="Übernehmen", exact=True).press("Enter")
                langform.locator("[data-interface-language-pending]").wait_for(state="visible")
                if (guard_posts or page.url != receipt_url or page.locator("html").get_attribute("lang") != "de"
                        or gross.input_value() != "24.90"
                        or receipt_file.evaluate("element => element.files[0]?.name") != "language-guard.txt"):
                    raise AssertionError("Blocked language change posted or changed an unsaved receipt")
            finally:
                page.remove_listener("request", record_guard_post)

            # Discard only the synthetic edit and prove the clean retry stays on the page.
            receipt_file.evaluate("element => element.form.reset()")
            expect(receipt_file.locator("xpath=ancestor::form[1]")).not_to_have_attribute("data-so-dirty", "1")
            with page.expect_navigation(wait_until="domcontentloaded"):
                langform.get_by_role("button", name="Übernehmen", exact=True).press("Enter")
            if page.url != receipt_url or page.locator("html").get_attribute("lang") != "en":
                raise AssertionError("Clean mobile retry did not retain the receipt URL and filter")
            page.locator('button[aria-controls="main-navigation"]').press("Enter")
            langform.locator('select[name="language"]').select_option("de")
            with page.expect_navigation(wait_until="domcontentloaded"):
                langform.get_by_role("button", name="Apply", exact=True).press("Enter")
            if page.locator("html").get_attribute("lang") != "de":
                raise AssertionError("Mobile smoke could not restore the synthetic account language")
            # Keep the actual language POST pending while typing into a different form.
            page.goto(receipt_url, wait_until="load")
            toggle.press("Enter")
            langform.locator('select[name="language"]').select_option("en")
            language_url = f"{BASE_URL}/documents/settings/language"
            delayed_posts = []

            def hold_language_change(route):
                # The browser has sent the POST but cannot receive the 204 until fulfill.
                response = route.fetch()
                try:
                    if response.status != 204:
                        raise AssertionError(f"Unexpected language response: {response.status}")
                    receipt_file.set_input_files({
                        "name": "language-response-guard.txt", "mimeType": "text/plain", "buffer": b"synthetic receipt",
                    })
                    gross.fill("42.90")
                    expect(receipt_file.locator("xpath=ancestor::form[1]")).to_have_attribute("data-so-dirty", "1")
                finally:
                    route.fulfill(response=response)

            def record_delayed_post(req):
                if req.method == "POST":
                    delayed_posts.append(req.url)

            page.on("request", record_delayed_post)
            page.route(language_url, hold_language_change)
            try:
                with page.expect_response(
                    lambda response: response.url == language_url and response.request.method == "POST"
                ) as delivered:
                    langform.get_by_role("button", name="Übernehmen", exact=True).press("Enter")
                if delivered.value.status != 204:
                    raise AssertionError("Browser did not receive the real successful language response")
                saved = langform.locator("[data-interface-language-saved-with-edits]")
                expect(saved).to_be_visible()
                expect(saved).to_contain_text("Sprache gespeichert")
                expect(langform).not_to_have_attribute("aria-busy", "true")
                if delayed_posts != [language_url]:
                    raise AssertionError(f"Expected exactly one language POST, observed {len(delayed_posts)} POSTs")
                expect(page).to_have_url(receipt_url)
                expect(page.locator("html")).to_have_attribute("lang", "de")
                expect(gross).to_have_value("42.90")
                if receipt_file.evaluate("element => element.files[0]?.name") != "language-response-guard.txt":
                    raise AssertionError("The delayed language response did not preserve the synthetic attachment")
            finally:
                page.unroute(language_url, hold_language_change)
                page.remove_listener("request", record_delayed_post)

            # Discard the synthetic edits only, then use the saved preference on reload.
            receipt_file.evaluate("element => element.form.reset()")
            expect(receipt_file.locator("xpath=ancestor::form[1]")).not_to_have_attribute("data-so-dirty", "1")
            page.reload(wait_until="domcontentloaded")
            if page.url != receipt_url or page.locator("html").get_attribute("lang") != "en":
                raise AssertionError("The successful language change was not retained")
            toggle.press("Enter")
            langform.locator('select[name="language"]').select_option("de")
            with page.expect_navigation(wait_until="domcontentloaded"):
                langform.get_by_role("button", name="Apply", exact=True).press("Enter")
            page.set_viewport_size({"width": 1440, "height": 1000})
            page.goto(current_view, wait_until="domcontentloaded")

            run_mcp_smoke(page, output_dir=OUTPUT_DIR, run_id=RUN_ID, checks=summary["mcp_ui"]["checks"])
            run_litellm_smoke(page, output_dir=OUTPUT_DIR, checks=summary.setdefault("litellm_ui", {"checks": []})["checks"])
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(f"{BASE_URL}/documents/", wait_until="domcontentloaded")
            run_mcp_smoke(page, output_dir=OUTPUT_DIR, run_id=RUN_ID, checks=summary["mcp_ui"]["checks"])
            run_litellm_smoke(page, output_dir=OUTPUT_DIR, checks=summary.setdefault("litellm_ui", {"checks": []})["checks"])
            page.set_viewport_size({"width": 1440, "height": 1000})
            page.goto(f"{BASE_URL}/documents/", wait_until="domcontentloaded")

            raw_links = page.locator(
                "a.nav-link:not(.dropdown-toggle), a.dropdown-item"
            ).evaluate_all(
                """elements => elements.map(element => ({
                    label: (element.innerText || element.textContent || '').replace(/\\s+/g, ' ').trim(),
                    href: element.href
                }))"""
            )

            navigation: list[dict[str, str]] = []
            seen_navigation_urls: set[str] = set()
            for item in raw_links:
                label = compact(str(item.get("label", "")))
                href = canonical_browser_url(str(item.get("href", "")))
                if (
                    not label
                    or not href
                    or not browser_page_candidate(href, BASE_URL)
                    or href in seen_navigation_urls
                ):
                    continue
                seen_navigation_urls.add(href)
                navigation.append(
                    {"label": label, "href": href, "source": "navigation"}
                )

            if os.environ.get("BROWSER_EXPECT_NON_LOOPBACK") == "1":
                motion_url = BASE_URL + "/datalogger/android-motion"
                validate_same_origin_target(base_url=BASE_URL, target_url=motion_url)
                # Probe the expected denial without navigating Chromium to a device-only page.
                denied = page.request.get(motion_url, max_redirects=0)
                summary["android_motion_remote_status"] = denied.status
                if denied.status != 403:
                    failures.append(f"Android-Bewegungsseite muss extern HTTP 403 liefern, nicht {denied.status}.")

            # Scoped JSON is not a crawl page. Verify it in the authenticated
            # browser's request context; no intentional console 404 navigation.
            summary["quick_search_collection_contract"] = probe_quick_search_collection(
                page.request, base_url=BASE_URL,
            )

            route_seeds = load_route_inventory(
                summary,
                base_url=BASE_URL,
                route_inventory_path=ROUTE_INVENTORY_PATH,
            )
            if SCOPE == "all-pages":
                selected = [*navigation, *route_seeds]
            elif SCOPE == "all-navigation":
                selected = navigation
            elif SCOPE == "core":
                by_label = {item["label"]: item for item in navigation}
                selected = []
                missing = []
                for label in CORE_LABELS:
                    item = by_label.get(label)
                    if item is None:
                        missing.append(label)
                    else:
                        selected.append(item)
                if missing:
                    failures.append(
                        "Kernnavigation fehlt: " + ", ".join(missing)
                    )
            else:
                raise RuntimeError(
                    f"Unbekannter BROWSER_SCREENSHOT_SCOPE: {SCOPE!r}"
                )

            if not selected:
                raise RuntimeError("Keine Browser-Seiten für den Screenshot-Test gefunden.")

            queue = frontier.queue
            enqueue = frontier.enqueue
            if SCOPE == "all-pages":
                page.on("request", frontier.observe_document_request)

            for item in selected:
                enqueue(item)

            number = 0
            while queue:
                if number >= MAX_PAGES:
                    failures.append(
                        f"Browser-Crawl hat das Limit von {MAX_PAGES} Seiten erreicht; "
                        f"{len(queue)} URL(s) blieben ungeprüft."
                    )
                    break

                item = queue.popleft()
                number += 1
                label = item["label"]
                url = item["href"]
                entry: dict[str, object] = {
                    "label": label,
                    "requested_url": url,
                    "source": item.get("source", "unknown"),
                }
                try:
                    response = page.goto(url, wait_until="domcontentloaded")
                    try:
                        page.wait_for_load_state("networkidle", timeout=3_000)
                    except PlaywrightTimeoutError:
                        pass
                    page.wait_for_timeout(150)

                    status = response.status if response is not None else None
                    content_type = (
                        response.headers.get("content-type", "")
                        if response is not None
                        else ""
                    )
                    entry["status"] = status
                    entry["content_type"] = content_type
                    entry["final_url"] = page.url

                    if not same_primary_origin(page.url, BASE_URL):
                        entry["external_redirect"] = True
                        failures.append(
                            f"{label}: Weiterleitung außerhalb der Testinstanz ({page.url})"
                        )
                        pages.append(entry)
                        continue

                    is_html = "text/html" in content_type.casefold()
                    entry["html"] = is_html
                    if is_html:
                        entry["layout_checks"] = check_readable_layout(page)
                        for check in entry["layout_checks"]:
                            if check["collapsed_text"]:
                                failures.append(f"{label}: zusammengedrückter Text bei {check['viewport_width']}px")
                        filename = f"{number:04d}-{slug(label)}.png"
                        page.screenshot(
                            path=str(OUTPUT_DIR / filename),
                            full_page=True,
                            animations="disabled",
                        )
                        entry["screenshot"] = filename
                        write_html_snapshot(
                            page,
                            label,
                            f"peer-a-{number:04d}",
                            summary,
                            failures,
                        )

                        if SCOPE == "all-pages":
                            discovered_targets = discover_links(page, base_url=BASE_URL)
                            entry["discovered_urls"] = len(discovered_targets)
                            for discovered in discovered_targets:
                                enqueue(discovered)

                    source = str(entry.get("source") or "")
                    status_is_failure = (
                        status is None
                        or status >= 500
                        or status == 404
                        or (source != "route-inventory" and status >= 400)
                    )
                    if status_is_failure:
                        failures.append(
                            f"{label}: HTTP {status if status is not None else 'unbekannt'} ({url})"
                        )
                    elif status is not None and status >= 400:
                        entry["access_limited"] = True
                    if "/auth/login" in page.url:
                        failures.append(
                            f"{label}: unerwartet zur Anmeldung umgeleitet ({url})"
                        )
                except PlaywrightError as exc:
                    entry["error"] = str(exc)
                    failures.append(f"{label}: Browserfehler: {exc}")
                pages.append(entry)

            if PEER_TO_PEER:
                try:
                    run_peer_to_peer(
                        page,
                        browser,
                        summary,
                        failures,
                    )
                except Exception as exc:
                    record_p2p_check(
                        summary,
                        "peer_to_peer_flow",
                        False,
                        f"{type(exc).__name__}: {exc}",
                    )
                    failures.append(
                        "Peer-to-Peer-Browser-Test: "
                        f"{type(exc).__name__}: {exc}"
                    )

            context.close()
            browser.close()

    except Exception as exc:
        failures.append(f"Fataler Browser-Testfehler: {type(exc).__name__}: {exc}")

    summary["font_awesome_css_replaced"] = css_replaced
    summary["font_awesome_vendor_request_count"] = len(vendor_requests)
    summary["primary_browser_request_count"] = observed_requests
    if not observed_requests:
        failures.append("Keine Browser-Anfragen erfasst; der Vendor-Netztest ist ungültig.")
    summary["font_awesome_vendor_paths"] = sorted(set(vendor_requests))
    network_failure = font_awesome_network_failure(
        legacy_off=FONT_AWESOME_OFF, requested=len(vendor_requests), replaced=css_replaced,
    )
    if network_failure:
        failures.append(network_failure)

    update_route_coverage(summary)
    if SCOPE == "all-pages":
        failures.extend(
            route_coverage_failures(summary)
        )
    write_tested_url_manifest(summary, output_dir=OUTPUT_DIR)
    write_screenshot_gallery(summary, output_dir=OUTPUT_DIR)

    if page_errors:
        failures.append(f"{len(page_errors)} JavaScript-Page-Error(s) erkannt.")
    if server_errors:
        failures.append(f"{len(server_errors)} HTTP-5xx-Antwort(en) erkannt.")
    if FAIL_ON_CONSOLE_ERRORS and console_errors:
        failures.append(f"{len(console_errors)} Browser-Console-Error(s) erkannt.")

    (OUTPUT_DIR / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print(
        json.dumps(
            {
                "pages": len(pages),
                "html_snapshots": len(summary["html5"]["snapshots"]),  # type: ignore[index]
                "route_coverage": summary.get("route_coverage"),
                "discovery": summary.get("discovery"),
                "peer_to_peer": PEER_TO_PEER,
                "p2p_checks": summary["peer_to_peer"]["checks"],  # type: ignore[index]
                "android_motion_remote_status": summary.get("android_motion_remote_status"),
                "console_errors": len(console_errors),
                "console_error_details": [
                    {
                        "path": urlparse(error.get("url", "")).path,
                        "message": (error.get("text", "").splitlines() or [""])[0][:300],
                    }
                    for error in console_errors[:10]
                ],
                "page_errors": len(page_errors),
                "page_error_details": [
                    {
                        "browser": error.get("browser", ""),
                        "path": urlparse(error.get("url", "")).path,
                        "message": (error.get("text", "").splitlines() or [""])[0][:300],
                    }
                    for error in page_errors[:10]
                ],
                "server_errors": len(server_errors),
                "failures": failures,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
