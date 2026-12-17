import copy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from app.finance_scan_profiles import clean_scan_layout, FolderScanGeometryRequired, FolderScanProfileConflict, FolderScanProfiles


FOLDER = "c" * 64
PROFILE = "a" * 32
LAYOUT = {"version": 1, "groups": [{
    "kind": "booking_group", "bounds": [.2, .30, .8, .36],
    "lines": [[.2, .31, .5, .36], [.3, .30, .8, .32]],
}], "regions": [{"kind": "folio", "bounds": [.75, .02, .98, .10]}]}


class FinanceScanProfilesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = FolderScanProfiles(Path(directory.name))

    def test_revision_remains_available_to_prior_staple(self):
        a = self.store.save("owner", FOLDER, PROFILE, LAYOUT, expected_version=0)
        changed = copy.deepcopy(LAYOUT)
        changed["regions"][0]["bounds"] = [.15, .84, .40, .90]
        b = self.store.save("owner", FOLDER, PROFILE, changed, expected_version=1)
        self.assertNotEqual(a.digest, b.digest)
        self.assertEqual(self.store.read("owner", FOLDER, PROFILE).version, 2)
        self.assertEqual(self.store.read("owner", FOLDER, PROFILE, version=1), a)
        self.assertEqual(self.store.read("owner", FOLDER, PROFILE, version=2), b)
        self.assertIsNone(self.store.read("owner", FOLDER, PROFILE, version=0))

    def test_owner_folder_and_profile_are_distinct(self):
        v = self.store.save("owner", FOLDER, PROFILE, LAYOUT, expected_version=0)
        for owner, folder, profile in (("other", FOLDER, PROFILE), ("owner", "d" * 64, PROFILE),
                                       ("owner", FOLDER, "e" * 32)):
            self.assertIsNone(self.store.read(owner, folder, profile, version=1))
        self.assertEqual(self.store.read("owner", FOLDER, PROFILE), v)

    def test_stale_editor_does_not_replace_snapshot(self):
        a = self.store.save("owner", FOLDER, PROFILE, LAYOUT, expected_version=0)
        with self.assertRaises(FolderScanProfileConflict):
            self.store.save("owner", FOLDER, PROFILE, LAYOUT, expected_version=0)
        self.assertEqual(self.store.save("owner", FOLDER, PROFILE, LAYOUT, expected_version=1), a)
        self.assertEqual(self.store.read("owner", FOLDER, PROFILE), a)

    def test_two_editors_one_wins_without_losing_current_layout(self):
        def save():
            try:
                return self.store.save("owner", FOLDER, PROFILE, LAYOUT, expected_version=0).version
            except FolderScanProfileConflict:
                return None

        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(lambda _: save(), range(2)))
        self.assertCountEqual(result, [1, None])
        self.assertEqual(self.store.read("owner", FOLDER, PROFILE).version, 1)

    def test_layout_preserves_only_valid_geometry(self):
        normalized = clean_scan_layout(LAYOUT)
        self.assertEqual(normalized["groups"][0]["lines"][0], [.3, .3, .8, .32])
        for extra in ("raw_text", "account", "filename"):
            bad = copy.deepcopy(LAYOUT)
            bad["groups"][0][extra] = "not a geometry field"
            with self.assertRaises(ValueError):
                clean_scan_layout(bad)
        bad = copy.deepcopy(LAYOUT)
        bad["regions"][0]["bounds"][0] = float("nan")
        with self.assertRaises(ValueError):
            clean_scan_layout(bad)
        bad = copy.deepcopy(LAYOUT)
        bad["groups"].append(bad["groups"][0])
        with self.assertRaises(ValueError):
            clean_scan_layout(bad)


    def test_statement_geometry_version_does_not_change_legacy_digest(self):
        old = self.store.save("owner", FOLDER, PROFILE, LAYOUT, expected_version=0)
        geometry = {"booking_band": [.2, .8],
                    "columns": {"date": [.05, .2], "purpose": [.2, .7], "amount": [.7, .95]},
                    "folio": [.75, .02, .98, .10], "closing": [.5, .84, .98, .95]}
        revision = self.store.save("owner", FOLDER, PROFILE, {"version": 2, "statement": geometry}, expected_version=1)
        self.assertEqual(geometry, revision.layout["statement"])
        self.assertEqual(old, self.store.read("owner", FOLDER, PROFILE, version=1))
        self.assertEqual(revision, self.store.read("owner", FOLDER, PROFILE))
        self.assertNotEqual(old.digest, revision.digest)
        with self.assertRaises(FolderScanGeometryRequired):
            self.store.save("owner", FOLDER, PROFILE, LAYOUT, expected_version=2)
        self.assertEqual(revision, self.store.read("owner", FOLDER, PROFILE))
        self.assertIsNone(self.store.read("another", FOLDER, PROFILE))

    def test_statement_geometry_rejects_account_text_and_overlap(self):
        geometry = {"booking_band": [.2, .8], "columns": {"date": [.05, .2], "amount": [.7, .95]},
                    "folio": [.75, .02, .98, .10]}
        for key in ("account", "currency", "text", "filename"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                clean_scan_layout({"version": 2, "statement": {**geometry, key: "synthetic"}})
        with self.assertRaisesRegex(ValueError, "overlaps"):
            clean_scan_layout({"version": 2, "statement": {**geometry, "closing": [.5, .6, .9, .8]}})
        with self.assertRaisesRegex(ValueError, "overlapping"):
            clean_scan_layout({"version": 2, "statement": {**geometry, "columns": {
                "date": [.05, .75], "amount": [.7, .95],
            }}})
