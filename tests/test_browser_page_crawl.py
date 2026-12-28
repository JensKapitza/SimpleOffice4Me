from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path


BROWSER_DIR = Path(__file__).resolve().parent / "browser"
if str(BROWSER_DIR) not in sys.path:
    sys.path.insert(0, str(BROWSER_DIR))

from page_crawl import (  # noqa: E402
    CrawlFrontier,
    browser_page_candidate,
    canonical_browser_url,
    font_awesome_asset,
    font_awesome_network_failure,
    font_awesome_stylesheet,
    load_route_inventory,
    normalize_discovered_targets,
    route_coverage_failures,
    update_route_coverage,
    write_tested_url_manifest,
)
from route_inventory import browser_candidate  # noqa: E402


class BrowserPageCrawlTests(unittest.TestCase):
    def test_font_awesome_rehearsal_matches_only_local_icon_css(self):
        origin = "http://127.0.0.1:8080"
        self.assertTrue(font_awesome_stylesheet(
            origin + "/static/vendor/fontawesome-7.3.1/css/all.min.css?v=1", origin,
        ))
        self.assertTrue(font_awesome_stylesheet(
            origin + "/static/fontawesome-free-5.15.3-web/css/all.min.css", origin,
        ))
        for path in (
            origin + "/static/vendor/bootstrap-5.3.8/css/bootstrap.min.css",
            origin + "/static/vendor/fontawesome-7.3.1/webfonts/fa-solid-900.woff2",
            "http://127.0.0.1:8081/static/vendor/fontawesome-7.3.1/css/all.min.css",
            "https://example.invalid/static/vendor/fontawesome-7.3.1/css/all.min.css",
        ):
            with self.subTest(path=path):
                self.assertFalse(font_awesome_stylesheet(path, origin))

    def test_font_awesome_zero_request_guard_detects_local_css_fonts_and_scripts(self):
        origin = "http://127.0.0.1:8080"
        for path in (
            "/static/vendor/fontawesome-7.3.1/css/all.min.css",
            "/static/vendor/fontawesome-7.3.1/webfonts/fa-solid-900.woff2",
            "/static/fontawesome-free-5.15.3-web/js/all.js?v=1",
        ):
            with self.subTest(path=path):
                self.assertTrue(font_awesome_asset(origin + path, origin))
        self.assertFalse(font_awesome_asset(origin + "/static/css/app.css", origin))
        self.assertFalse(font_awesome_asset(
            "http://127.0.0.1:8081/static/vendor/fontawesome-test/css/all.min.css", origin,
        ))
        self.assertEqual("", font_awesome_network_failure(legacy_off=False, requested=0, replaced=0))
        self.assertTrue(font_awesome_network_failure(legacy_off=False, requested=1, replaced=0))
        self.assertTrue(font_awesome_network_failure(legacy_off=True, requested=0, replaced=0))
        self.assertEqual("", font_awesome_network_failure(legacy_off=True, requested=1, replaced=1))

    def test_web_layout_does_not_import_font_awesome_by_default(self):
        layout = (BROWSER_DIR.parents[1] / "templates" / "layout.html").read_text(encoding="utf-8")
        self.assertNotIn("fontawesome-", layout.casefold())
        self.assertIn("bootstrap.min.css", layout)

    def test_android_motion_is_not_seeded_in_the_remote_docker_crawl(self):
        self.assertEqual(
            (False, "native-android-acceptance"),
            browser_candidate("/datalogger/android-motion", "datalogger.android_motion"),
        )
        self.assertEqual((True, ""), browser_candidate("/datalogger/", "datalogger.index"))

    def test_disabled_contextflow_routes_are_not_browser_crawl_candidates(self):
        self.assertEqual(
            (False, "feature-disabled"),
            browser_candidate("/contextflow/", "contextflow.dashboard"),
        )
        self.assertEqual(
            (True, ""),
            browser_candidate(
                "/contextflow/", "contextflow.dashboard", contextflow_enabled=True
            ),
        )

    def test_android_motion_has_native_coverage_not_generic_browser_navigation(self):
        base = "http://127.0.0.1:8080"
        route = "/datalogger/android-motion"
        self.assertEqual((False, "native-android-acceptance"), browser_candidate(route, "datalogger.android_motion"))
        self.assertFalse(browser_page_candidate(base + route, base))
        self.assertFalse(browser_page_candidate(base + route + "?reload=1", base))
        self.assertFalse(browser_page_candidate(base + route + "?view=table", base))
        self.assertTrue(browser_page_candidate(base + "/datalogger/", base))
        self.assertTrue(browser_page_candidate(base + "/library", base))
        self.assertTrue(browser_page_candidate(base + "/android/device-sources/", base))
        self.assertEqual((True, ""), browser_candidate("/datalogger/", "datalogger.index"))

    def test_android_motion_history_is_covered_by_native_acceptance(self):
        base = "http://127.0.0.1:8080"
        route = "/datalogger/android-motion/history"
        self.assertEqual(
            (False, "native-android-acceptance"),
            browser_candidate(route, "datalogger.open_android_motion_history"),
        )
        self.assertFalse(browser_page_candidate(base + route, base))
        self.assertFalse(browser_page_candidate(base + route + "?channel_id=fixture", base))
        self.assertEqual((True, ""), browser_candidate("/datalogger/", "datalogger.index"))
        self.assertTrue(browser_page_candidate(base + "/datalogger/channels/fixture", base))

    def test_nested_api_routes_are_not_html_inventory_candidates(self):
        base = "http://127.0.0.1:8080"
        routes = (
            ("/printershare/api/health", "printershare_quickwins.api_health"),
            ("/resource-commander/api/list", "resource_commander.list_entries"),
            ("/vault/api/v1/generate-password", "vault.api_generate_password"),
            ("/printershare/API/jobs", "printershare.jobs"),
        )
        for rule, endpoint in routes:
            with self.subTest(rule=rule):
                self.assertEqual((False, "protocol-or-api"), browser_candidate(rule, endpoint))
                self.assertFalse(browser_page_candidate(base + rule, base))
        self.assertEqual((True, ""), browser_candidate("/printershare/", "printershare.index"))
        self.assertTrue(browser_page_candidate(base + "/printershare/", base))

    def test_quick_search_collection_is_scoped_json_not_navigation(self):
        base = "http://127.0.0.1:8080"
        route = "/documents/quick-search/collection"
        self.assertEqual((False, "non-page-get"), browser_candidate(route, "documents.quick_search_collection"))
        self.assertFalse(browser_page_candidate(base + route, base))
        self.assertFalse(browser_page_candidate(base + route + "?entry=fixture", base))
        self.assertEqual((True, ""), browser_candidate("/documents/quick-search", "documents.quick_search"))
        self.assertTrue(browser_page_candidate(base + "/documents/quick-search", base))
        # Neither the exact endpoint classification nor path exclusion masks a
        # similarly named future HTML page.
        self.assertTrue(browser_page_candidate(base + route + "/details", base))
        self.assertEqual((True, ""), browser_candidate(route + "/details", "documents.quick_search_collection_details"))

    def test_ipxe_menu_protocol_routes_not_crawled_but_admin_page_is(self):
        base = "http://127.0.0.1:8080"
        for rule, endpoint in (
            ("/network-boot/menu", "network_boot_http.ipxe_menu"),
            ("/network-boot/choice", "network_boot_http.ipxe_menu_choice"),
        ):
            with self.subTest(rule=rule):
                self.assertEqual((False, "protocol-or-api"), browser_candidate(rule, endpoint))
                self.assertFalse(browser_page_candidate(base + rule, base))
                self.assertFalse(browser_page_candidate(base + rule + "?arch=bios", base))
        admin = "/admin/mini-services/network-boot"
        self.assertEqual((True, ""), browser_candidate(admin, "network_boot_admin.index"))
        self.assertTrue(browser_page_candidate(base + admin, base))

    def test_reaction_room_page_is_crawled_but_its_protected_qr_image_is_not(self):
        base = "http://127.0.0.1:8080"
        room = "/kids/reaktionsparcours/rooms"
        qr = room + "/qr"
        self.assertEqual((True, ""), browser_candidate(room, "kids_reaction.rooms"))
        self.assertTrue(browser_page_candidate(base + room, base))
        self.assertEqual((False, "non-page-get"), browser_candidate(qr, "kids_reaction.room_qr"))
        self.assertFalse(browser_page_candidate(base + qr, base))
        self.assertFalse(browser_page_candidate(base + qr + "?code=ABCD2345", base))

    def test_canonical_url_keeps_view_and_drops_volatile_query(self):
        actual = canonical_browser_url(
            "http://127.0.0.1:8080/admin/federation"
            "?month=2026-09&view=transfers&page=4#queue"
        )
        self.assertEqual(
            "http://127.0.0.1:8080/admin/federation?view=transfers",
            actual,
        )

    def test_browser_candidate_rejects_non_pages_and_sensitive_links(self):
        base = "http://127.0.0.1:8080"
        rejected = (
            "https://example.invalid/settings",
            f"{base}/api/v3/capabilities",
            f"{base}/documents/abc/download",
            f"{base}/auth/google",
            f"{base}/share/abc?token=secret",
            f"{base}/service-worker.js",
        )
        for url in rejected:
            with self.subTest(url=url):
                self.assertFalse(browser_page_candidate(url, base))

        self.assertTrue(
            browser_page_candidate(
                f"{base}/admin/federation?view=files",
                base,
            )
        )

    def test_dynamic_discovery_keeps_only_safe_same_origin_pages(self):
        base = "http://127.0.0.1:8080"
        raw = [
            {
                "label": "Kontakt",
                "href": f"{base}/contacts/abc",
                "source": "dom-link",
            },
            {
                "label": "Kontakt duplicate",
                "href": f"{base}/contacts/abc#details",
                "source": "history-api",
            },
            {
                "label": "Frame",
                "href": f"{base}/admin/health",
                "source": "dom-frame",
            },
            {
                "label": "GET form",
                "href": f"{base}/documents/search?q=ignored&view=compact",
                "source": "dom-get-form",
            },
            {
                "label": "API",
                "href": f"{base}/api/v3/capabilities",
                "source": "dom-link",
            },
            {
                "label": "Secret",
                "href": f"{base}/share/abc?token=secret",
                "source": "dom-link",
            },
            {
                "label": "Download",
                "href": f"{base}/documents/abc/export",
                "source": "dom-link",
            },
            {
                "label": "External",
                "href": "https://example.invalid/admin",
                "source": "dom-link",
            },
            {
                "label": "Other port",
                "href": "http://127.0.0.1:8081/admin",
                "source": "dom-link",
            },
        ]

        discovered = normalize_discovered_targets(raw, base_url=base)

        self.assertEqual(
            [
                {
                    "label": "Kontakt",
                    "href": f"{base}/contacts/abc",
                    "source": "dom-link",
                },
                {
                    "label": "Frame",
                    "href": f"{base}/admin/health",
                    "source": "dom-frame",
                },
                {
                    "label": "GET form",
                    "href": f"{base}/documents/search?view=compact",
                    "source": "dom-get-form",
                },
            ],
            discovered,
        )

    def test_dynamic_discovery_skips_download_marked_links(self):
        base = "http://127.0.0.1:8080"
        discovered = normalize_discovered_targets(
            [
                {
                    "label": "Export",
                    "href": f"{base}/reports/view",
                    "source": "dom-link",
                    "download": True,
                }
            ],
            base_url=base,
        )
        self.assertEqual([], discovered)

    def test_frontier_bounds_queries_and_reports_rejections(self):
        base = "http://127.0.0.1:8080"
        summary = {"crawl_skipped_query_variants": 0}
        frontier = CrawlFrontier(summary, base_url=base, max_query_variants=1)

        self.assertTrue(
            frontier.enqueue(
                {"label": "One", "href": f"{base}/reports?view=one", "source": "dom-link"}
            )
        )
        self.assertFalse(
            frontier.enqueue(
                {"label": "Duplicate", "href": f"{base}/reports?view=one#x", "source": "history-api"}
            )
        )
        self.assertFalse(
            frontier.enqueue(
                {"label": "Two", "href": f"{base}/reports?view=two", "source": "dom-link"}
            )
        )
        self.assertFalse(
            frontier.enqueue(
                {"label": "External", "href": "https://example.invalid/reports", "source": "dom-link"}
            )
        )

        self.assertEqual(1, summary["crawl_skipped_query_variants"])
        self.assertEqual(1, frontier.discovery["duplicate_urls"])
        self.assertEqual(1, frontier.discovery["rejected_urls"])
        self.assertEqual({"dom-link": 1}, frontier.discovery["queued_by_source"])
        self.assertEqual(1, len(frontier.queue))

    def test_route_inventory_seeds_static_pages_only(self):
        payload = {
            "route_count": 3,
            "browser_candidate_count": 3,
            "static_browser_candidate_count": 2,
            "dynamic_browser_candidate_count": 1,
            "routes": [
                {
                    "rule": "/mail",
                    "endpoint": "mail_routes.index",
                    "dynamic": False,
                    "browser_candidate": True,
                    "path_regex": "^/mail$",
                },
                {
                    "rule": "/admin/federation",
                    "endpoint": "admin.federation",
                    "dynamic": False,
                    "browser_candidate": True,
                    "path_regex": "^/admin/federation$",
                },
                {
                    "rule": "/contacts/<contact_id>",
                    "endpoint": "documents.contact",
                    "dynamic": True,
                    "browser_candidate": True,
                    "path_regex": "^/contacts/[^/]+$",
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            inventory = Path(tmp) / "routes.json"
            inventory.write_text(
                json.dumps(payload),
                encoding="utf-8",
            )
            summary: dict[str, object] = {}
            seeds = load_route_inventory(
                summary,
                base_url="http://127.0.0.1:8080",
                route_inventory_path=inventory,
            )

        self.assertEqual(
            {
                "http://127.0.0.1:8080/mail",
                "http://127.0.0.1:8080/admin/federation",
            },
            {item["href"] for item in seeds},
        )
        self.assertTrue(summary["route_inventory"]["loaded"])

    def test_route_coverage_failures_require_all_static_pages(self):
        summary: dict[str, object] = {
            "route_coverage": {
                "available": True,
                "uncovered_static": [
                    {"rule": "/new-page", "endpoint": "new.page"},
                ],
                "uncovered_dynamic": [
                    {"rule": "/contacts/<contact_id>", "endpoint": "contacts.detail"},
                ],
            }
        }

        failures = route_coverage_failures(summary)
        self.assertEqual(1, len(failures))
        self.assertIn("/new-page", failures[0])

        # Unmaterialized dynamic URL templates are diagnostic, not actionable failures.
        self.assertEqual(failures, route_coverage_failures(summary))

    def test_tested_url_manifest_maps_urls_to_screenshots(self):
        summary: dict[str, object] = {
            "pages": [
                {
                    "status": 200,
                    "html": True,
                    "source": "route-inventory",
                    "screenshot": "0001-settings.png",
                    "requested_url": "http://127.0.0.1:8080/settings",
                    "final_url": "http://127.0.0.1:8080/settings",
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            write_tested_url_manifest(summary, output_dir=output)
            manifest = (output / "tested-urls.tsv").read_text(encoding="utf-8")

        self.assertIn("0001-settings.png", manifest)
        self.assertIn("http://127.0.0.1:8080/settings", manifest)

    def test_route_coverage_matches_reachable_dynamic_page(self):
        summary: dict[str, object] = {
            "pages": [
                {
                    "requested_url":
                        "http://127.0.0.1:8080/contacts/contact-123",
                    "final_url":
                        "http://127.0.0.1:8080/contacts/contact-123",
                }
            ],
            "route_inventory": {
                "loaded": True,
                "browser_candidate_count": 2,
                "routes": [
                    {
                        "rule": "/contacts/<contact_id>",
                        "endpoint": "documents.contact",
                        "dynamic": True,
                        "browser_candidate": True,
                        "path_regex": "^/contacts/[^/]+$",
                    },
                    {
                        "rule": "/settings/mail",
                        "endpoint": "mail_routes.settings",
                        "dynamic": False,
                        "browser_candidate": True,
                        "path_regex": "^/settings/mail$",
                    },
                ],
            },
        }

        update_route_coverage(summary)

        coverage = summary["route_coverage"]
        self.assertEqual(1, coverage["covered_candidates"])
        self.assertEqual(
            [{"rule": "/settings/mail", "endpoint": "mail_routes.settings"}],
            coverage["uncovered_static"],
        )
        self.assertEqual([], coverage["uncovered_dynamic"])


if __name__ == "__main__":
    unittest.main()
