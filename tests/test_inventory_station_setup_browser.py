"""Chromium acceptance of the real Mini-Station setup download."""
from contextlib import contextmanager
import json
import os
import re
import threading
import unittest

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None
from werkzeug.serving import make_server

from app import app
from tests.http_api_fixture import PublicHttpTestCase


@contextmanager
def app_origin():
    server = make_server("127.0.0.1", 0, app, threaded=True)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


@unittest.skipUnless(os.getenv("SIMPLEOFFICE_STATION_SETUP_BROWSER") == "1", "Chromium station gate")
class InventoryStationSetupBrowserTests(PublicHttpTestCase):
    def test_preparing_a_station_downloads_the_exact_plan(self):
        if sync_playwright is None:
            self.fail("Chromium station gate requires Playwright")
        with app_origin() as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(accept_downloads=True, service_workers="block")
                page.goto(origin + "/auth/login")
                username = page.locator('input[name="username"]')
                username.fill("owner")
                page.locator('input[name="password"]').fill("test-only-api-password")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator("form").filter(has=username).locator('button[type="submit"]').click()
                page.goto(origin + "/inventory/capture/intake")
                page.locator('a[href="/inventory/capture/intake/station-setup"]').click()
                scanner_posts = []
                page.on("request", lambda req: scanner_posts.append(req.method) if req.method == "POST" else None)
                guide = page.locator("details#station-image-help")
                expect(guide.locator("dd").first).not_to_be_visible()
                guide.locator("summary").press("Enter")
                expect(guide.locator("dd").first).to_be_visible()
                self.assertEqual(["trixie-arm64", "forky-arm64-preview", "trixie-armel-zero", "trixie-amd64-test"],
                                 guide.locator("code").all_text_contents())
                expect(guide.locator("dd").nth(3)).to_contain_text(re.compile(r"No SD image|kein SD-Abbild"))
                device = page.locator("[data-station-device-choice]")
                device.locator("summary").press("Enter")
                picker = device.locator("[data-board-choice]")
                board_result = device.locator("[data-board-result]")
                picker.select_option("amd64")
                expect(board_result).to_contain_text("trixie-amd64-test")
                expect(board_result).to_contain_text("SHA256SUMS")
                expect(board_result).to_contain_text("NoCloud")
                expect(board_result).to_contain_text(re.compile(r"No default password|Kein Standardpasswort"))
                x64_link = device.locator('[data-board-reference="amd64"]')
                zero_link = device.locator('[data-board-reference="armel-zero"]')
                expect(x64_link).to_be_visible()
                expect(x64_link).to_contain_text("mini-station-trixie-amd64-test")
                picker.select_option("armel-zero")
                expect(board_result).to_contain_text("trixie-armel-zero")
                expect(zero_link).to_be_visible()
                expect(zero_link).to_contain_text("trixie-armel-zero-sd-test")
                expect(zero_link.locator("a")).to_have_attribute("href", "https://github.com/JensKapitza/SimpleOffice4Me/actions/workflows/pi-ministation-image.yml")
                expect(x64_link).not_to_be_visible()
                picker.select_option("legacy")
                expect(board_result).to_contain_text(re.compile(r"Kein geprüftes SD-Abbild|No verified SD image"))
                expect(zero_link).not_to_be_visible()
                picker.select_option("trixie")
                expect(board_result).to_contain_text("ARM64")
                expect(zero_link).not_to_be_visible()
                picker.select_option("pico-rp2350")
                expect(board_result).to_contain_text("RP2350")
                picker.select_option("esp32")
                expect(board_result).to_contain_text(re.compile(r"unterschiedliche Firmware|different firmware"))
                sense = device.locator('[data-board-reference="xiao-esp32s3-sense"]')
                upstream = device.locator('[data-board-reference="xiao-esp32s3"]')
                picker.select_option("xiao-esp32s3-sense")
                expect(board_result).to_contain_text("OV5640")
                expect(sense).to_be_visible()
                expect(upstream).not_to_be_visible()
                expect(sense.locator("a")).to_have_attribute("href", "https://wiki.seeedstudio.com/xiao_esp32s3_getting_started/")
                picker.select_option("xiao-esp32s3")
                expect(upstream).to_be_visible()
                expect(sense).not_to_be_visible()
                expect(upstream.locator("a")).to_have_attribute("href", "https://micropython.org/download/SEEED_XIAO_ESP32S3/")
                picker.select_option("")
                expect(upstream).not_to_be_visible()
                expect(board_result).not_to_contain_text("ESP32")
                self.assertEqual([], scanner_posts)
                probe = page.locator("[data-usb-scanner-test]")
                def verify_visible_label(kind):
                    figure = probe.locator(f'[data-usb-test-label="{kind}"]')
                    expect(figure).to_be_visible()
                    label = figure.locator("img")
                    label.scroll_into_view_if_needed()
                    expect(label).to_have_attribute("loading", "lazy")
                    expect(label).to_have_attribute("decoding", "async")
                    expect(label).to_have_js_property("complete", True)
                    self.assertGreater(label.evaluate("async img => { await img.decode(); return img.naturalWidth; }"), 0)

                scanner_input = probe.locator("[data-usb-test-input]")
                scanner_status = probe.locator("[data-usb-test-status]")
                verify_visible_label("ean")
                scanner_input.fill("9780140328721")
                scanner_input.press("Enter")
                expect(scanner_status).to_have_text(probe.get_attribute("data-match") + " " + probe.get_attribute("data-enter"))
                self.assertTrue(page.url.endswith("/station-setup"))
                probe.locator("[data-usb-test-kind]").select_option("qr")
                verify_visible_label("qr")
                scanner_input.fill("BOX-ZY-07")
                scanner_input.press("Tab")
                expect(scanner_status).to_have_text(probe.get_attribute("data-mismatch") + " " + probe.get_attribute("data-tab"))
                probe.locator("[data-usb-test-kind]").select_option("code128")
                verify_visible_label("code128")
                scanner_input.fill("BOX-YZ-07")
                probe.locator("[data-usb-test-compare]").click()
                expect(scanner_status).to_have_text(probe.get_attribute("data-match"))
                status_panel = page.locator("[data-station-status]")
                status_file = status_panel.locator("[data-status-file]")
                status_message = status_panel.locator("[data-status-message]")
                state = {
                    "state": "unpaired", "hardware": "Raspberry Pi Zero 2 W", "arch": "aarch64",
                    "image_profile": "trixie-arm64", "image_model_match": "target",
                    "network_join": "not_requested", "local_store": "not_initialized", "setup_plan": "not_provided",
                }

                def read_report(report):
                    status_file.set_input_files({
                        "name": "state.json", "mimeType": "application/json",
                        "buffer": json.dumps(report).encode(),
                    })

                page.context.set_offline(True)
                read_report(state)
                expect(status_message).to_have_text(status_panel.get_attribute("data-target"))
                expect(status_panel.locator("[data-status-board]")).to_have_text("Raspberry Pi Zero 2 W")
                x64_report = {**state, "hardware": "x64 PC/VM", "arch": "x86_64", "image_profile": "trixie-amd64-test"}
                read_report(x64_report)
                expect(status_message).to_have_text(status_panel.get_attribute("data-target"))
                expect(status_panel.locator("[data-status-image]")).to_have_text("trixie-amd64-test")
                read_report({**x64_report, "arch": "armv6l"})
                expect(status_message).to_have_text(status_panel.get_attribute("data-invalid"))
                expect(status_panel.locator("[data-status-details]")).to_be_hidden()
                read_report({**state, "hardware": "Raspberry Pi Zero W", "arch": "armv6l",
                             "image_profile": "trixie-armel-zero"})
                expect(status_message).to_have_text(status_panel.get_attribute("data-target"))
                expect(status_panel.locator("[data-status-image]")).to_have_text("trixie-armel-zero")
                read_report({**state, "hardware": "Raspberry Pi Zero W", "image_model_match": "different"})
                expect(status_message).to_have_text(status_panel.get_attribute("data-different"))
                read_report({**state, "hardware": "Raspberry Pi Zero W", "extra": "never-display-this"})
                expect(status_message).to_have_text(status_panel.get_attribute("data-invalid"))
                expect(status_panel.locator("[data-status-details]")).to_be_hidden()
                self.assertNotIn("never-display-this", status_panel.inner_text())
                network = page.locator("[data-station-network]")
                observation = network.locator("[data-network-observation-time]")
                expect(observation).to_be_hidden()
                self.assertEqual(observation.locator("time").count(), 0)
                network.locator("summary").click()
                network_file = network.locator("[data-network-file]")
                network_message = network.locator("[data-network-message]")
                network_details = network.locator("[data-network-details]")
                network_status = {
                    "network_probe": "observed", "pairing": "not_implemented",
                    "wifi": {"link": "waiting", "ip": "none_observed"},
                    "ethernet": {"link": "up", "ip": "present"},
                }

                def read_network(report):
                    network_file.set_input_files({
                        "name": "network.json", "mimeType": "application/json",
                        "buffer": json.dumps(report).encode(),
                    })

                read_network(network_status)
                expect(network_message).to_have_text(network.get_attribute("data-observed"))
                for transport, value in (("wifi", "waiting"), ("ethernet", "up")):
                    expect(network.locator(f'[data-transport="{transport}"][data-stage="link"]')).to_have_text(
                        network.get_attribute(f"data-{value}"))
                for transport, value in (("wifi", "missing"), ("ethernet", "present")):
                    expect(network.locator(f'[data-transport="{transport}"][data-stage="ip"]')).to_have_text(
                        network.get_attribute(f"data-{value}"))
                expect(network.locator('[data-transport="ethernet"][data-stage="ipv4"]')).to_have_text(
                    network.get_attribute("data-unknown"))
                detailed_network = {
                    **network_status,
                    "wifi": {"link": "up", "ip": "present", "ipv4": "none_observed", "ipv6": "present"},
                    "ethernet": {**network_status["ethernet"], "ipv4": "present", "ipv6": "none_observed"},
                }
                read_network(detailed_network)
                expect(network.locator('[data-transport="wifi"][data-stage="ipv4"]')).to_have_text(
                    network.get_attribute("data-missing"))
                expect(network.locator('[data-transport="wifi"][data-stage="ipv6"]')).to_have_text(
                    network.get_attribute("data-present"))
                device_table = network.locator("[data-network-interfaces]")
                report_with_devices = {
                    **detailed_network,
                    "observed_at": "2026-12-07T10:00:00Z",
                    "wifi_interfaces": [
                        {"bus": "internal", "stage": "connected", "dhcp4": "observed",
                         "link": "up", "ipv4": "present", "ipv6": "none_observed"},
                        {"bus": "usb", "stage": "authentication", "dhcp4": "unknown",
                         "link": "waiting", "ipv4": "none_observed", "ipv6": "none_observed"},
                    ],
                }
                read_network(report_with_devices)
                expect(device_table.locator("tbody tr")).to_have_count(2)
                expect(device_table.locator("tbody tr").nth(1)).to_contain_text("USB")
                expect(device_table.locator("tbody tr").nth(1)).not_to_contain_text("DHCPv4-Konfiguration beobachtet")
                expect(observation.locator("time")).to_have_text("2026-12-07 10:00:00 UTC")
                expect(observation.locator("time")).to_have_attribute("datetime", "2026-12-07T10:00:00Z")
                read_network({**report_with_devices, "observed_at": "2026-02-29T10:00:00Z"})
                expect(network_message).to_have_text(network.get_attribute("data-invalid"))
                expect(device_table).to_be_hidden()
                expect(network_details).to_be_hidden()
                expect(observation).to_be_hidden()
                expect(observation.locator("time")).to_have_count(0)
                read_network(network_status)
                expect(network_message).to_have_text(network.get_attribute("data-observed"))
                expect(network_details).to_be_visible()
                expect(device_table).to_be_hidden()
                expect(observation).to_be_hidden()
                expect(observation.locator("time")).to_have_count(0)
                read_network({**report_with_devices, "wifi_interfaces": [
                    {**report_with_devices["wifi_interfaces"][0], "ssid": "never-display-this"},
                ]})
                expect(network_message).to_have_text(network.get_attribute("data-invalid"))
                expect(device_table).to_be_hidden()
                expect(observation).to_be_hidden()
                expect(observation.locator("time")).to_have_count(0)
                read_network({**network_status, "ssid": "never-display-this"})
                expect(network_message).to_have_text(network.get_attribute("data-invalid"))
                expect(network_details).to_be_hidden()
                self.assertNotIn("never-display-this", network.inner_text())
                unknown = {"link": "unknown", "ip": "unknown"}
                read_network({**network_status, "network_probe": "unavailable", "wifi": unknown, "ethernet": unknown})
                expect(network_message).to_have_text(network.get_attribute("data-unavailable"))
                expect(network_details).to_be_hidden()
                wifi = page.locator("[data-station-wifi-capabilities]")
                wifi.locator("summary").click()
                wifi_picker = wifi.locator("[data-capabilities-file]")
                wifi_message = wifi.locator("[data-capabilities-message]")
                wifi_table = wifi.locator("[data-capabilities-details]")
                radios = [
                    {"mesh_point_declared": True, "ap_client_channels": None},
                    {"mesh_point_declared": False, "ap_client_channels": 1},
                ]

                def read_wifi(report):
                    wifi_picker.set_input_files({
                        "name": "wifi-capabilities.json", "mimeType": "application/json",
                        "buffer": json.dumps(report).encode(),
                    })

                read_wifi({"wifi_capabilities": "observed", "radios": radios})
                expect(wifi_message).to_have_text(wifi.get_attribute("data-observed"))
                expect(wifi_table.locator("tbody tr")).to_have_count(2)
                expect(wifi_table.locator("tbody tr").nth(0)).to_contain_text(wifi.get_attribute("data-declared"))
                expect(wifi_table.locator("tbody tr").nth(1)).to_contain_text(wifi.get_attribute("data-one-channel"))
                read_wifi({"wifi_capabilities": "observed", "radios": [{**radios[0], "phy": "never-display-this"}]})
                expect(wifi_message).to_have_text(wifi.get_attribute("data-invalid"))
                expect(wifi_table).to_be_hidden()
                self.assertNotIn("never-display-this", wifi.inner_text())
                read_wifi({"wifi_capabilities": "unavailable", "reason": "no_radio_reported", "radios": []})
                expect(wifi_message).to_contain_text(re.compile(r"no Wi-Fi radio|kein Funkmodul"))
                expect(wifi_table).to_be_hidden()
                page.context.set_offline(False)
                self.assertEqual([], scanner_posts)
                form = page.locator('form[action="/inventory/capture/intake/station-setup"]')
                expect(form).to_be_visible()
                form.locator("#station-id").fill("lager-1")
                form.locator("#station-scanner").select_option("usb-hid")
                with page.expect_download() as download_info:
                    form.locator('button[type="submit"]').click()
                download = download_info.value
                self.assertEqual("plan.json", download.suggested_filename)
                self.assertEqual(
                    {"schema": 1, "station_id": "lager-1", "scanner": "usb-hid"},
                    json.loads(download.path().read_bytes()),
                )
            finally:
                browser.close()
