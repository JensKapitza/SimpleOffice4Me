from pathlib import Path
import stat
import tempfile
import unittest

from station_identity_preview import prepare_station, public_fingerprint


class StationIdentityTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.media = [self.root / name for name in ("a", "b")]
        for item in self.media:
            item.mkdir()
            (item / "plan.json").write_bytes(b'{"schema":1,"station_id":"entrance"}\n')

    def test_equal_secret_free_plans_get_separate_persistent_keys(self):
        a, b = [prepare_station(root, "entrance") for root in self.media]
        self.assertNotEqual(a, b)
        self.assertEqual(self.media[0].joinpath("plan.json").read_bytes(),
                         self.media[1].joinpath("plan.json").read_bytes())
        for root, pin in zip(self.media, (a, b), strict=True):
            target = root / "entrance"
            key = target / "station.key"
            self.assertEqual(0o700, stat.S_IMODE(target.stat().st_mode))
            self.assertEqual(0o600, stat.S_IMODE(key.stat().st_mode))
            self.assertEqual(pin, public_fingerprint(key))
            self.assertEqual(["station.key"], sorted(p.name for p in target.iterdir()))

    def test_preparing_again_or_on_symlink_does_not_change_the_key(self):
        old = prepare_station(self.media[0], "entrance")
        with self.assertRaises(FileExistsError):
            prepare_station(self.media[0], "entrance")
        (self.media[1] / "entrance").symlink_to(self.media[0] / "entrance", target_is_directory=True)
        with self.assertRaises(FileExistsError):
            prepare_station(self.media[1], "entrance")
        with self.assertRaises(ValueError):
            prepare_station(self.media[1], "../entrance")
        self.assertEqual(old, public_fingerprint(self.media[0] / "entrance" / "station.key"))
