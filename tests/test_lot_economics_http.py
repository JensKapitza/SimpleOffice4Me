"""Use the real authenticated Flask page, without writing business data."""

from bs4 import BeautifulSoup

from app import app
from tests.http_api_fixture import PublicHttpTestCase


class LotEconomicsHttpTests(PublicHttpTestCase):
    endpoint = "/library/lots/estimate"

    def values(self):
        return {
            "current_revenue": "150,00", "current_credits": "0", "current_cost": "25",
            "current_minutes": "90", "current_rate": "60",
            "alternative_revenue": "80", "alternative_credits": "0", "alternative_cost": "15",
            "alternative_minutes": "0", "alternative_rate": "", "sunk": "400",
        }

    def estimate(self, data):
        return self.client.post(self.endpoint, data=data,
                                headers=self._csrf_headers(self.client, self.endpoint))

    def test_compare_future_cost_with_labor_and_no_persistence(self):
        response = self.estimate(self.values())
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        html = BeautifulSoup(response.data, "html.parser")
        for key, euros in (("current", 35), ("alternative", 65), ("delta", 30), ("sunk", 400)):
            self.assertRegex(html.select_one(f"#estimate-{key}").text, rf"^{euros}[,.]00")
        self.assertNotIn(b'id="estimate-delta"', self.client.get(self.endpoint).data)

    def test_missing_is_not_zero_and_invalid_numbers_are_marked(self):
        data = self.values()
        data["current_rate"] = ""
        response = self.estimate(data)
        self.assertEqual(200, response.status_code)
        result = BeautifulSoup(response.data, "html.parser")
        self.assertRegex(result.select_one("#estimate-delta").text, r"^(Offen|Unknown)$")
        data["current_rate"] = "1.001"
        response = self.estimate(data)
        self.assertEqual(400, response.status_code)
        self.assertIn(b'aria-describedby="current_rate-error"', response.data)
        self.assertNotIn(b'id="estimate-delta"', response.data)

    def test_shows_time_limit_without_guessing_remaining_minutes(self):
        data = self.values()
        data.update(current_revenue="65", current_cost="0", current_minutes="", current_rate="30",
                    alternative_revenue="35", alternative_cost="0", alternative_minutes="0")
        html = BeautifulSoup(self.estimate(data).data, "html.parser")
        self.assertEqual("60", html.select_one("#estimate-max-minutes").text)
        self.assertIn("61", html.select_one("#estimate-work-limit").text)
        self.assertRegex(html.select_one("#estimate-work-limit").text, r"gleichauf|equal")

        data.update(current_minutes="0", current_rate="")
        html = BeautifulSoup(self.estimate(data).data, "html.parser")
        self.assertEqual("unknown", html.select_one("#estimate-work-limit")["data-state"])
        self.assertRegex(html.select_one("#estimate-current").text, r"^65[,.]00")
        self.assertIsNone(html.select_one("#estimate-max-minutes"))

        data.update(current_revenue="30", current_rate="0")
        html = BeautifulSoup(self.estimate(data).data, "html.parser")
        self.assertEqual("alternative-ahead", html.select_one("#estimate-work-limit")["data-state"])

    def test_admin_discovers_estimate_and_stock_on_library_landing(self):
        library = self.client.get("/library")
        self.assertEqual(200, library.status_code)
        page = BeautifulSoup(library.data, "html.parser")
        link = page.select_one("main [data-recovery-compare]")
        self.assertEqual(self.endpoint, link["href"])
        self.assertIsNone(page.select_one(f'nav a[href="{self.endpoint}"]'))
        self.assertEqual(200, self.client.get(link["href"]).status_code)
        movements = page.select_one('main a[href="/library/lots"]')
        self.assertIsNotNone(movements)
        self.assertEqual(200, self.client.get(movements["href"]).status_code)

    def test_admin_only_and_csrf(self):
        self.assertGreaterEqual(self.client.post(self.endpoint, data=self.values()).status_code, 400)
        self._register(self.client, "estimate-viewer")
        viewer = app.test_client()
        self._login(viewer, "estimate-viewer")
        self.assertEqual(403, viewer.get(self.endpoint).status_code)
        library = viewer.get("/library")
        self.assertNotIn(b"data-recovery-compare", library.data)
        self.assertNotIn(b'href="/library/lots"', library.data)
        self.assertEqual(403, viewer.get("/library/lots").status_code)
        headers = self._csrf_headers(viewer, "/library")
        self.assertEqual(403, viewer.post(self.endpoint, data=self.values(), headers=headers).status_code)
