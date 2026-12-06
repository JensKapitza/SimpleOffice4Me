"""Work navigation and software use the existing shared object catalog."""

from unittest.mock import patch

from app import app
from app.inventory_asset_types import is_software_type
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase


HUB = "/inventory/manage"
OBJECTS = "/documents/objects"


class InventoryWorkHubTests(PublicHttpTestCase):
    def test_hub_links_to_existing_stock_locations_and_software_catalog(self):
        self.assertEqual(302, app.test_client().get(HUB).status_code)
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        low = store.create({"name": "M8 screw box", "type": "consumable", "quantity": "2",
                            "min_stock": "8", "unit": "pcs"}, "owner")
        page = self.client.get(HUB)
        self.assertEqual(200, page.status_code)
        html = page.get_data(as_text=True)
        self.assertIn(f'href="{HUB}"', html)
        self.assertIn('aria-labelledby="nav-work"', html)
        self.assertIn(f'href="{OBJECTS}?asset=software"', html)
        self.assertIn('href="/inventory" data-inventory-scan-link', html)
        self.assertEqual(200, self.client.get("/inventory").status_code)
        self.assertIn('href="/library#locations"', html)
        self.assertIn("M8 screw box", html)
        self.assertIn(low["object_id"], html)

    def test_software_and_licences_are_filtered_but_use_the_same_creation_route(self):
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        store.create({"name": "Example Graphics", "type": "Software"}, "owner")
        store.create({"name": "Example Editor Subscription", "type": "Lizenz"}, "owner")
        store.create({"name": "Example Hardware", "type": "device", "description": "software compatible"}, "owner")
        response = self.client.get(OBJECTS, query_string={"asset": "software", "q": "Example"})
        self.assertEqual(200, response.status_code)
        html = response.get_data(as_text=True)
        self.assertIn('name="asset" value="software"', html)
        self.assertIn('value="Software"', html)
        self.assertIn("Example Graphics", html)
        self.assertIn("Example Editor Subscription", html)
        self.assertNotIn("Example Hardware", html)
        created = self.client.post(OBJECTS + "?asset=software", data={"name": "Local Designer", "type": "Software"},
                                   headers=self._csrf_headers(self.client, OBJECTS))
        self.assertEqual(302, created.status_code)
        self.assertEqual(["Local Designer"], [row["name"] for row in store.objects("Local Designer")])
        self.assertIn("Example Hardware", self.client.get(OBJECTS).get_data(as_text=True))

    def test_object_table_filters_and_preserves_existing_edit_route(self):
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        item = store.create({"name": "Lagerlampe", "type": "Gerät", "location": "Kiste A",
                             "description": "<strong>Prüfstück</strong>"}, "owner")
        store.create({"name": "Zweitlampe", "type": "Gerät", "location": "Kiste B"}, "owner")
        params = [("view", "table"), ("location", "Kiste A"), ("columns_set", "1"),
                  ("column", "identifier"), ("sort", "description")]
        page = self.client.get(OBJECTS, query_string=params)
        self.assertEqual(200, page.status_code)
        html = page.get_data(as_text=True)
        self.assertIn("<summary>Lagerlampe</summary>", html)
        self.assertNotIn("<summary>Zweitlampe</summary>", html)
        self.assertIn("&lt;strong&gt;Prüfstück&lt;/strong&gt;", html)
        self.assertIn(f'href="{OBJECTS}/{item["object_id"]}"', html)
        self.assertEqual(302, app.test_client().get(OBJECTS, query_string=params).status_code)

    def test_inventory_row_stock_distinguishes_recorded_zero_from_a_single_item(self):
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        store.create({"name": "Leerer Schraubenkasten", "type": "consumable", "quantity": "0", "unit": "Stück"}, "owner")
        store.create({"name": "Kupfervorrat", "type": "consumable", "quantity": "2.5", "unit": "kg"}, "owner")
        store.create({"name": "Einzelnes Gerät", "type": "Gerät"}, "owner")
        store.create({"name": "Softwareplan", "type": "Software", "quantity": "4", "unit": "Seats"}, "owner")
        markup = self.client.get(OBJECTS, query_string={"view": "table"}).get_data(as_text=True)
        for name, quantity in (("Leerer Schraubenkasten", "0 Stück"), ("Kupfervorrat", "2.5 kg")):
            row = markup.split(f"<summary>{name}</summary>", 1)[1].split("</tr>", 1)[0]
            self.assertIn('data-record-field="bulk-stock"', row)
            self.assertIn(f"<strong>{quantity}</strong>", row)
            self.assertNotIn("data-copies-url", row)
        single = markup.split("<summary>Einzelnes Gerät</summary>", 1)[1].split("</tr>", 1)[0]
        self.assertNotIn('data-record-field="bulk-stock"', single)
        self.assertIn("data-copies-url", single)
        software = self.client.get(OBJECTS, query_string={"view": "table", "asset": "software"}).get_data(as_text=True)
        self.assertNotIn("bulk-stock", software)

    def test_location_filter_uses_the_entire_path_without_matching_a_shared_prefix(self):
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        shared = ("Werkstatt " + "A" * 52 + " / Regal " + "B" * 51 + " / Kiste")
        one = shared + " Links"
        two = shared + " Rechts"
        self.assertGreater(len(shared), 120)
        left = store.create({"name": "Linke Kiste", "type": "shelf", "location": one}, "owner")
        right = store.create({"name": "Rechte Kiste", "type": "shelf", "location": two}, "owner")
        prefix = store.create({"name": "Kürzerer Altpfad", "type": "shelf", "location": one[:120]}, "owner")
        for path, match, excluded in ((one, left, (right, prefix)), (two, right, (left, prefix))):
            response = self.client.get(OBJECTS, query_string={"view": "table", "location": path})
            self.assertEqual(200, response.status_code)
            html = response.get_data(as_text=True)
            self.assertIn(f'<option value="{path}" selected>', html)
            self.assertIn(f'href="{OBJECTS}/{match["object_id"]}"', html)
            for record in excluded:
                self.assertNotIn(f'href="{OBJECTS}/{record["object_id"]}"', html)

    def test_selected_property_marks_only_known_manual_overrides_as_manual(self):
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        first = store.create({"name": "Manual source fixture", "type": "Sensor",
                              "fields": {"range": "100", "ignored": "Not requested"}}, "owner")
        with patch("app.object_store.utc_now", return_value="2026-12-03T17:22:05+01:00"):
            store.set_override(first["object_id"], "range", "20", "private-actor-fixture")
        store.create({"name": "Stored source fixture", "type": "Sensor",
                      "fields": {"range": "60"}}, "owner")
        base = {"view": "table", "type": "Sensor"}
        ordinary = self.client.get(OBJECTS, query_string=base).get_data(as_text=True)
        self.assertNotIn("data-property-source", ordinary)
        for selection, source, value in (("20", "manual", "20"), ("60", "stored", "60")):
            page = self.client.get(OBJECTS, query_string={
                **base, "property": "range", "property_kind": "number", "property_match": selection})
            self.assertEqual(200, page.status_code)
            markup = page.get_data(as_text=True)
            self.assertIn(f'data-property-source="{source}"', markup)
            self.assertIn(f'<strong>{value}</strong>', markup)
            self.assertNotIn("<strong>100</strong>", markup)
            self.assertNotIn("<td>100</td>", markup)
            if source == "manual":
                self.assertIn("data-property-original", markup)
                self.assertIn("<span>100</span>", markup)
                self.assertIn('data-property-corrected-at datetime="2026-12-03T16:22:05+00:00"', markup)
                self.assertNotIn("private-actor-fixture", markup)
            else:
                self.assertNotIn("data-property-original", markup)
                self.assertNotIn("data-property-corrected-at", markup)
            self.assertNotIn("Not requested", markup)
            self.assertNotIn(f'data-property-source="{"stored" if source == "manual" else "manual"}"', markup)
        store.clear_override(first["object_id"], "range", "owner")
        restored = self.client.get(OBJECTS, query_string={**base, "property": "range",
                                   "property_kind": "number", "property_match": "100"}).get_data(as_text=True)
        self.assertIn('data-property-source="stored"', restored)
        self.assertNotIn('data-property-source="manual"', restored)
        self.assertNotIn("data-property-original", restored)
        self.assertNotIn("data-property-corrected-at", restored)

    def test_title_variants_in_selected_property_find_the_same_object(self):
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        book = store.create({"name": "Buch S-15", "type": "Buch",
                             "fields": {"title": "Originalatlas", "irrelevant": "Nicht angeforderter Wert"}}, "owner")
        store.set_override(book["object_id"], "title", "Handschriftatlas", "owner")
        other = store.create({"name": "Anderes Buch", "type": "Buch",
                              "fields": {"title": "Anderer Titel"}}, "owner")
        base = {"view": "table", "type": "Buch", "property": "title"}
        for q in ("Originalatlas", "Handschriftatlas"):
            with self.subTest(q=q):
                html = self.client.get(OBJECTS, query_string={**base, "q": q}).get_data(as_text=True)
                self.assertIn(f'href="{OBJECTS}/{book["object_id"]}"', html)
                self.assertNotIn(f'href="{OBJECTS}/{other["object_id"]}"', html)
                self.assertIn("<strong>Handschriftatlas</strong>", html)
                self.assertIn("<span>Originalatlas</span>", html)
                self.assertNotIn("Nicht angeforderter Wert", html)
        filter_page = self.client.get(OBJECTS, query_string={**base, "property_match": "Originalatlas"})
        self.assertNotIn("<summary>Buch S-15", filter_page.get_data(as_text=True))
        self.assertEqual("Originalatlas", store.object(book["object_id"])["fields"]["title"])

    def test_table_property_is_opt_in_and_can_sort_or_filter_as_number(self):
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        for name, value in (("Alpha", "10"), ("Bravo", "2,5"), ("Charlie", ""), ("Delta", "unknown")):
            store.create({"name": name, "type": "Sensor", "fields": {"Messbereich": value, "Intern": "not listed"}},
                         "owner")
        base = {"view": "table", "type": "Sensor"}
        normal = self.client.get(OBJECTS, query_string=base).get_data(as_text=True)
        self.assertNotIn("<th scope=\"col\">Messbereich</th>", normal)
        params = {**base, "property": "Messbereich", "property_kind": "number", "sort": "custom_property"}
        expanded = self.client.get(OBJECTS, query_string=params).get_data(as_text=True)
        self.assertIn("<th scope=\"col\">Messbereich</th>", expanded)
        self.assertNotIn("not listed", expanded)
        self.assertLess(expanded.index("<summary>Bravo"), expanded.index("<summary>Alpha"))
        self.assertLess(expanded.index("<summary>Alpha"), expanded.index("<summary>Charlie"))
        found = self.client.get(OBJECTS, query_string={**params, "property_match": "2.50"}).get_data(as_text=True)
        self.assertIn("<summary>Bravo", found)
        self.assertNotIn("<summary>Alpha", found)
        invalid = self.client.get(OBJECTS, query_string={**params, "property_match": "NaN"}).get_data(as_text=True)
        self.assertNotIn("<summary>Bravo", invalid)
        self.assertIn('role="status" class="text-danger"', invalid)
        self.assertEqual("2,5", store.objects("Bravo")[0]["fields"]["Messbereich"])

    def test_table_property_uses_manual_override_and_never_matches_a_truncated_prefix(self):
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        first = store.create({"name": "Manual sensor", "type": "Sensor",
                              "fields": {"range": "10", "code": "x" * 200 + "a"}}, "owner")
        store.create({"name": "Stock sensor", "type": "Sensor", "fields": {"range": "5", "code": "x" * 121}}, "owner")
        store.set_override(first["object_id"], "range", "2", "owner")
        store.set_override(first["object_id"], "manual_only", "verified", "owner")
        params = {"view": "table", "property": "range", "property_kind": "number", "sort": "custom_property"}

        def html(**values):
            return self.client.get(OBJECTS, query_string={**params, **values}).get_data(as_text=True)

        ordered = html()
        self.assertLess(ordered.index("<summary>Manual sensor"), ordered.index("<summary>Stock sensor"))
        self.assertIn("<summary>Manual sensor", html(property_match="2"))
        self.assertNotIn("<summary>Manual sensor", html(property_match="10"))
        self.assertIn("<td>verified</td>", html(property="manual_only", property_kind="text"))
        self.assertIn("<summary>Stock sensor", html(property="code", property_kind="text", property_match="x" * 121))
        self.assertNotIn("<summary>Manual sensor", html(property="code", property_kind="text", property_match="x" * 200))
        self.assertIn('role="status" class="text-danger"', html(property="code", property_kind="text", property_match="x" * 201))
        self.assertEqual("10", store.object(first["object_id"])["fields"]["range"])

    def test_table_quality_filter_distinguishes_missing_invalid_and_zero_during_search(self):
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        store.create({"name": "Sensor Empty probe", "type": "Sensor"}, "owner")
        store.create({"name": "Sensor Zero probe", "type": "Sensor", "fields": {"limit": "0"}}, "owner")
        bad = store.create({"name": "Sensor Bad probe", "type": "Sensor",
                            "fields": {"limit": "not a number"}}, "owner")
        corrected = store.create({"name": "Sensor Fixed probe", "type": "Sensor",
                                  "fields": {"limit": "not a number"}}, "owner")
        store.set_override(corrected["object_id"], "limit", "0", "owner")
        store.create({"name": "Office", "type": "Software", "fields": {"Licence expiry": "2027-01-01"}}, "owner")
        base = {"view": "table", "type": "Sensor", "property": "limit", "property_kind": "number"}

        def page(**values):
            return self.client.get(OBJECTS, query_string={**base, **values}).get_data(as_text=True)

        missing = page(q="Empty probe", property_state="missing", property_match="0")
        self.assertIn("<summary>Sensor Empty probe", missing)
        self.assertIn('<option value="missing" selected>', missing)
        self.assertIn('name="property_state" value="missing"', missing)
        self.assertNotIn("<summary>Sensor Zero probe", page(property_state="missing"))
        invalid = page(property_state="invalid")
        self.assertIn("<summary>Sensor Bad probe", invalid)
        for excluded in ("Empty", "Zero", "Fixed"):
            self.assertNotIn(f"<summary>Sensor {excluded} probe", invalid)
        self.assertIn("<summary>Sensor Fixed probe", page(property_match="0"))
        self.assertIn('role="status" class="text-danger"', page(property_kind="text", property_state="invalid"))
        self.assertNotIn("Licence expiry", page())
        self.assertEqual("not a number", store.object(bad["object_id"])["fields"]["limit"])

    def test_exact_type_aliases_do_not_match_descriptive_hardware(self):
        for value in ("Software", " Software-Lizenz ", "  software   licence ", "Lizenz"):
            self.assertTrue(is_software_type(value))
        for value in ("Device with software", "Freie Leistung", "license server", None):
            self.assertFalse(is_software_type(value))

    def test_full_shortage_view_finds_older_items_missing_from_inventory_recent_list(self):
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        for idx in range(1, 10):
            store.create({"name": f"Shortage {idx:02}", "type": "consumable", "quantity": "2",
                          "min_stock": "8"}, "owner")
        for idx in range(80):
            store.create({"name": f"Healthy {idx:02}", "type": "consumable", "quantity": "10",
                          "min_stock": "8"}, "owner")
        target = HUB + "?stock=low"
        page = self.client.get(HUB).get_data(as_text=True)
        self.assertIn(f'href="{target}"', page)
        self.assertIn("Shortage 08", page)
        self.assertNotIn("Shortage 09", page)
        self.assertEqual(302, app.test_client().get(target).status_code)
        full = self.client.get(target)
        self.assertEqual(200, full.status_code)
        self.assertIn("no-store", full.headers["Cache-Control"])
        html = full.get_data(as_text=True)
        for idx in range(1, 10):
            self.assertIn(f"Shortage {idx:02}", html)
        self.assertNotIn("Healthy", html)
