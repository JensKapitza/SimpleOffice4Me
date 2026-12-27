import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def project_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(
        r'(?ms)^\[project\]\s.*?^version\s*=\s*["\x27]([^"\x27]+)["\x27]',
        text,
    )
    if not match:
        raise AssertionError("project version missing")
    return match.group(1)


class InstallableArtifactWorkflowTests(unittest.TestCase):
    def test_electron_delegates_lan_proxy_to_packaged_python_runtime(self):
        desktop_dir = ROOT / "desktop" / "electron"
        package = json.loads(
            (desktop_dir / "package.json").read_text(encoding="utf-8")
        )
        main_source = (desktop_dir / "main.js").read_text(encoding="utf-8")
        runtime_source = (ROOT / "desktop/python-setup/runtime_entry.py").read_text(encoding="utf-8")
        backend_builder = (ROOT / "desktop/python-setup/build_backend.py").read_text(encoding="utf-8")
        packaged_files = set(package["build"]["files"])
        local_requires = re.findall(
            r"require\(['\"](\./[^'\"]+)['\"]\)", main_source
        )
        for dependency in local_requires:
            with self.subTest(dependency=dependency):
                relative = dependency.removeprefix("./")
                candidates = {relative, relative + ".js", relative + "/index.js"}
                self.assertTrue(candidates & packaged_files)
        self.assertNotIn("createLanProxy", main_source)
        self.assertIn("configure_lan_proxy", runtime_source)
        self.assertIn('"--collect-all", "aiohttp"', backend_builder)

    def test_desktop_package_version_tracks_project(self):
        package = json.loads(
            (ROOT / "desktop" / "electron" / "package.json").read_text(encoding="utf-8")
        )
        self.assertEqual(package["version"], project_version())
        self.assertIn("sync:version", package["scripts"])
        self.assertIn("sync_project_version.py", package["scripts"]["sync:version"])

    def test_desktop_ci_publishes_verified_appimage(self):
        text = (ROOT / ".github" / "workflows" / "desktop-build.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("simpleoffice4me-linux-appimage-installable", text)
        self.assertIn("SimpleOffice4Me-Linux-x86_64.AppImage", text)
        self.assertIn("--appimage-version", text)
        self.assertIn("sha256sum", text)
        self.assertIn("npm run sync:version", text)

    def test_linux_quick_search_uses_signed_ubuntu_sources_only(self):
        workflow = (ROOT / ".github/workflows/desktop-build.yml").read_text(encoding="utf-8")
        step = workflow.split(
            "      - name: Verify packaged Linux Quick Search reveals an actual stored file", 1
        )[1].split("      - name:", 1)[0]
        self.assertIn("ubuntu_source=/etc/apt/sources.list.d/ubuntu.sources", step)
        self.assertIn('test -r "$ubuntu_source"', step)
        self.assertIn("Signed-By:", step)
        self.assertIn("ubuntu-archive-keyring", step)
        self.assertIn('apt_scope=(-o "Dir::Etc::sourcelist=$ubuntu_source" -o \'Dir::Etc::sourceparts=-\')', step)
        self.assertIn('sudo apt-get "${apt_scope[@]}" update', step)
        self.assertIn(
            'sudo apt-get "${apt_scope[@]}" install -y --no-install-recommends dbus-x11 xvfb xauth xdotool thunar',
            step,
        )
        self.assertNotIn("sudo apt-get update", step)
        self.assertNotIn("sudo apt-get install", step)
        self.assertIn("xvfb-run -a python desktop/ci/smoke-linux-quick-reveal.py", step)
        self.assertNotIn("dbus-run-session -- xvfb-run", step)
        harness = (ROOT / "desktop/ci/smoke-linux-quick-reveal.py").read_text(encoding="utf-8")
        self.assertIn('command = ["dbus-run-session", "--", sys.executable', harness)
        self.assertIn("subprocess.run(command, check=True)", harness)
        self.assertIn("cleanup_workspace(workspace)", harness)

    def test_apple_silicon_dmg_is_checked_and_launched_natively(self):
        workflow = (ROOT / ".github/workflows/desktop-build.yml").read_text(encoding="utf-8")
        self.assertIn("vars.SIMPLEOFFICE_MACOS_ARM64_RUNNER == 'macos-15' && 'macos-15' || 'macos-26'", workflow)
        self.assertIn("artifact: macos-arm64", workflow)
        runner = workflow.split("      - name: Verify native Apple Silicon runner", 1)[1].split("      - name:", 1)[0]
        self.assertIn("if: matrix.artifact == 'macos-arm64'", runner)
        self.assertIn('test "$(uname -m)" = arm64', runner)
        self.assertIn('test "$(node -p \'process.arch\')" = arm64', runner)
        self.assertIn("MACOSX_DEPLOYMENT_TARGET=13.0", runner)
        self.assertIn("os: macos-15-intel\n            artifact: macos-x64", workflow)
        smoke = workflow.split("      - name: Verify the Apple Silicon DMG", 1)[1].split("      - name:", 1)[0]
        self.assertIn("if: matrix.artifact == 'macos-arm64'", smoke)
        self.assertIn("SimpleOffice4Me-macos-arm64.dmg", smoke)
        self.assertEqual(smoke.count("-verify_arch arm64"), 2)
        self.assertIn('node desktop/ci/smoke-macos.cjs "$bundle" arm64', smoke)
        self.assertNotIn("continue-on-error", smoke)

    def test_intel_dmg_override_verifies_the_vendor_bundle_before_packaging(self):
        workflow = (ROOT / ".github/workflows/desktop-build.yml").read_text(encoding="utf-8")
        provision, remainder = workflow.split("      - name: Provision pinned Intel dmgbuild", 1)[1].split(
            "      - name: Package Electron app", 1,
        )
        self.assertIn("if: matrix.artifact == 'macos-x64'", provision)
        self.assertIn('test "$(uname -sm)" = "Darwin x86_64"', provision)
        self.assertIn("dmg-builder%401.2.7", provision)
        self.assertIn("fa3d91c8f9c4ac44c32cd223349a4154bdd94b09ec072c7a3cb62b11fe83f023", provision)
        unpack = provision.index("tar -xzf")
        self.assertLess(provision.index("shasum -a 256 -c -"), unpack)
        self.assertLess(unpack, provision.index('>> "$GITHUB_OUTPUT"'))
        package, next_step = remainder.split("      - name:", 1)
        self.assertIn("CUSTOM_DMGBUILD_PATH: ${{ steps.intel-dmgbuild.outputs.path }}", package)
        self.assertIn("run: npm run package:desktop", package)
        self.assertIn("lipo", next_step)
        self.assertIn('node desktop/ci/smoke-macos.cjs "$bundle"', next_step)

    def test_server_ci_publishes_verified_deb(self):
        text = (ROOT / ".github" / "workflows" / "server-deb-build.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("bash packaging/build-server.sh", text)
        self.assertIn("simpleoffice4me-server-deb-installable", text)
        self.assertIn("SimpleOffice4Me-Server-", text)
        self.assertIn("dpkg-deb -f", text)
        self.assertIn("debian:12-slim", text)
        self.assertIn("Test offline Python payload on Debian 12", text)
        self.assertIn("apt-get -s install", text)
        self.assertIn("sha256sum", text)

    def test_server_deb_declares_complete_system_dependencies(self):
        text = (ROOT / "packaging" / "build-fpm.sh").read_text(encoding="utf-8")
        required = [
            "poppler-utils",
            "tesseract-ocr",
            "tesseract-ocr-deu",
            "tesseract-ocr-eng",
            "imagemagick",
            "ghostscript",
            "default-jre-headless",
            "ffmpeg",
            "coturn",
            "clamav",
            "clamav-daemon",
            "libreoffice",
            "cups-client",
            "rsync",
            "openssh-client",
            "iproute2",
            "nftables",
        ]
        for dependency in required:
            with self.subTest(dependency=dependency):
                self.assertIn(dependency, text)
        self.assertIn('if [ "$BUILD_ROLE" = "server" ]', text)
        self.assertIn('FPM_DEPENDENCY_ARGS+=(--depends "$dependency")', text)
        self.assertIn('--depends "python3 (>= $PYTHON_SERIES)"', text)
        self.assertIn('--depends "python3 (<< $PYTHON_NEXT_SERIES)"', text)

    def test_server_deb_bundles_and_installs_python_feature_extras(self):
        build = (ROOT / "packaging" / "build-fpm.sh").read_text(encoding="utf-8")
        postinst = (ROOT / "packaging" / "postinst.sh").read_text(encoding="utf-8")
        self.assertIn('PYTHON_EXTRAS="ocr,sftp,banking,erasure"', build)
        self.assertIn(".install-extras", build)
        self.assertIn(".install-extras", postinst)
        self.assertIn('INSTALL_SPEC="simpleoffice4me[$INSTALL_EXTRAS]"', postinst)


if __name__ == "__main__":
    unittest.main()
