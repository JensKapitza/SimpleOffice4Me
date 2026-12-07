"""Public Geofabrik metadata redirect contract, without live downloads."""
from email.message import Message
from io import BytesIO
import unittest
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener
from urllib.response import addinfourl

from app.osm_address_storage import GEOFABRIK_REGIONS, _GeofabrikRedirectHandler, _geofabrik_target

LATEST = "https://download.geofabrik.de/europe/germany/nordrhein-westfalen/nordrhein-westfalen-latest.osm.pbf"
DATED = LATEST.replace("-latest.", "-261206.")


class GeofabrikVendorRedirectTests(unittest.TestCase):
    def test_all_regions_use_current_directory_layout(self):
        self.assertEqual(17, len(GEOFABRIK_REGIONS))
        for region, (_, url) in GEOFABRIK_REGIONS.items():
            with self.subTest(region=region):
                directory = "germany" if region == "germany" else f"germany/{region}"
                self.assertEqual(f"https://download.geofabrik.de/europe/{directory}/{region}-latest.osm.pbf", url)
                self.assertEqual(url, _geofabrik_target(url))

    def test_rejected_redirect_closes_response_without_second_request(self):
        for location in (
            "https://example.invalid/europe/test.osm.pbf",
            "http://download.geofabrik.de:80/europe/test.osm.pbf",
            "https://download.geofabrik.de/europe/test.osm.pbf?unexpected=1",
        ):
            with self.subTest(location=location):
                requests = []
                responses = []
                body = BytesIO(b"redirect")

                class FakeGeofabrik(HTTPSHandler):
                    def https_open(self, request):
                        requests.append(request.full_url)
                        headers = Message()
                        headers["Location"] = location
                        response = addinfourl(body, headers, request.full_url, 307)
                        response.msg = "fixture"
                        responses.append(response)
                        return response

                opener = build_opener(ProxyHandler({}), _GeofabrikRedirectHandler(), FakeGeofabrik())
                with self.assertRaises(ValueError):
                    opener.open(Request(LATEST), timeout=1)
                self.assertEqual([LATEST], requests)
                self.assertTrue(body.closed)

    def test_vendor_location_is_reissued_as_https_and_preserves_head(self):
        handler = _GeofabrikRedirectHandler()
        request = handler.redirect_request(Request(LATEST, method="HEAD"), None, 307, "", {}, DATED.replace("https:", "http:"))
        self.assertEqual(DATED, request.full_url)
        self.assertEqual("HEAD", request.get_method())

    def test_real_opener_dispatches_only_https_requests_through_redirect(self):
        requests = []

        class FakeGeofabrik(HTTPSHandler):
            def https_open(self, request):
                requests.append((request.full_url, request.get_method()))
                headers = Message()
                code = 200
                if request.full_url == LATEST:
                    headers["Location"] = DATED.replace("https:", "http:")
                    code = 307
                else:
                    headers["Content-Length"] = "1234"
                response = addinfourl(BytesIO(), headers, request.full_url, code)
                response.msg = "fixture"
                return response

        opener = build_opener(ProxyHandler({}), _GeofabrikRedirectHandler(), FakeGeofabrik())
        with opener.open(Request(LATEST, method="HEAD"), timeout=1) as response:
            self.assertEqual("1234", response.headers["Content-Length"])
        self.assertEqual([(LATEST, "HEAD"), (DATED, "HEAD")], requests)

    def test_vendor_download_preserves_range_validators(self):
        handler = _GeofabrikRedirectHandler()
        headers = {"Range": "bytes=17-", "If-Range": '"fixture"'}
        request = handler.redirect_request(Request(LATEST, headers=headers), None, 307, "", {}, DATED)
        self.assertEqual(DATED, request.full_url)
        self.assertEqual("GET", request.get_method())
        self.assertEqual(headers["Range"], request.get_header("Range"))
        self.assertEqual(headers["If-Range"], request.get_header("If-range"))

    def test_plain_http_initial_url_and_unapproved_redirect_are_refused(self):
        with self.assertRaises(ValueError):
            _geofabrik_target(LATEST.replace("https:", "http:"))
        with self.assertRaises(ValueError):
            _GeofabrikRedirectHandler().redirect_request(Request(LATEST), None, 307, "", {},
                                                         DATED.replace("download.geofabrik.de", "example.invalid"))
