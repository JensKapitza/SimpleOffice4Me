"""Public Geofabrik metadata redirect contract, without live downloads."""
from email.message import Message
from io import BytesIO
import unittest
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener
from urllib.response import addinfourl

from app.osm_address_storage import _GeofabrikRedirectHandler, _geofabrik_target

LATEST = "https://download.geofabrik.de/europe/germany/nordrhein-westfalen/nordrhein-westfalen-latest.osm.pbf"
DATED = LATEST.replace("-latest.", "-261206.")


class GeofabrikVendorRedirectTests(unittest.TestCase):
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
