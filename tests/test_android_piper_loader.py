"""Verify the strict Android Piper packaging contract without a network or APK."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import android_piper_loader as loader


class AndroidPiperLoaderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.package = self.root / "native"
        self.package.mkdir()
        self.asset = Mock()
        assets = SimpleNamespace(open=self.asset)
        context = SimpleNamespace(
            getApplicationInfo=lambda: SimpleNamespace(nativeLibraryDir=str(self.package)),
            getAssets=lambda: assets,
        )
        python = SimpleNamespace(getPlatform=lambda: SimpleNamespace(getApplication=lambda: context))
        self.start(patch.dict(sys.modules, {"java": SimpleNamespace(jclass=lambda _: python)}))
        self.library = self.start(patch.object(loader.ctypes, "CDLL"))
        self.library.return_value.simpleoffice_piper_abi.return_value = 1
        self.extract = self.start(patch.object(loader, "_asset_dir", return_value=self.root))

    def start(self, patcher):
        staged = patcher.start()
        self.addCleanup(patcher.stop)
        return staged

    def install_fixture(self):
        (self.package / "libsimpleoffice_piper.so").write_bytes(b"packaged placeholder")

    def test_missing_optional_bundle_leaves_library_unloaded_but_strict_mode_fails(self):
        self.assertFalse(loader.register_apk_provider(self.root))
        with self.assertRaisesRegex(RuntimeError, "^piper_native_library_not_extracted$"):
            loader.register_apk_provider(self.root, required=True)
        self.library.assert_not_called()
        self.asset.assert_not_called()

    def test_missing_asset_and_wrong_abi_report_separate_failures(self):
        self.install_fixture()
        self.asset.side_effect = OSError("no asset")
        with self.assertRaisesRegex(RuntimeError, "^piper_espeak_asset_unavailable$"):
            loader.register_apk_provider(self.root, required=True)
        self.library.assert_not_called()
        self.asset.side_effect = None
        self.library.return_value.simpleoffice_piper_abi.return_value = 0
        with self.assertRaisesRegex(RuntimeError, "^piper_native_abi_mismatch:0$"):
            loader.register_apk_provider(self.root, required=True)
        self.extract.assert_not_called()

    def test_uses_only_fixed_packaged_asset_and_native_library(self):
        self.install_fixture()
        register = self.start(patch.object(loader.android_piper_backend, "register_provider"))
        self.start(patch.dict(sys.modules, {
            "app.kids_piper_assets": SimpleNamespace(installed_model=lambda _: "")
        }))
        self.assertTrue(loader.register_apk_provider(self.root, required=True))
        self.asset.assert_called_once_with("android-piper/espeak-data-v1.tar.gz")
        self.asset.return_value.close.assert_called_once_with()
        self.library.assert_called_once_with(str(self.package / "libsimpleoffice_piper.so"))
        register.assert_called_once()
