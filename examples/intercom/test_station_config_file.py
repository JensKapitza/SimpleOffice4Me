from argparse import ArgumentParser
import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from station_config_file import config_args


class StationConfigFileTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "settings.toml"

    def parse(self, *args):
        parser = ArgumentParser(allow_abbrev=False)
        parser.add_argument("--port", type=int, required=True)
        parser.add_argument("--ca", required=True)
        return config_args(parser, {"port": int, "ca": str}, argv=args)

    def test_paths_are_relative_to_private_file(self):
        self.file.write_text('port = 4740\nca = "ca.pem"\n', encoding="utf-8")
        self.file.chmod(0o600)
        profile = self.parse("--config", str(self.file))
        self.assertEqual(4740, profile.port)
        self.assertEqual(str(self.file.with_name("ca.pem")), profile.ca)

    def test_rejects_mixed_settings_open_permissions_and_unknown_values(self):
        self.file.write_text('port = 4740\nca = "ca.pem"\n', encoding="utf-8")
        self.file.chmod(0o644)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.parse("--config", str(self.file))
        self.file.chmod(0o600)
        for args in (("--config", str(self.file), "--port", "80"), ("--config", str(self.file), "--config", str(self.file))):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.parse(*args)
        with self.file.open("a", encoding="utf-8") as target:
            target.write('host = "example.invalid"\n')
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.parse("--config", str(self.file))
