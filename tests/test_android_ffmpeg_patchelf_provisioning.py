"""Guard the narrow, signed APT source boundary for Android FFmpeg CI."""
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/install_android_ffmpeg_patchelf.sh"
APT_SOURCES = ROOT / "tools/android_ffmpeg_ubuntu.sources"


class AndroidFfmpegPatchelfProvisioningTest(unittest.TestCase):
    def test_only_signed_ubuntu_noble_sources_are_considered(self):
        actual = [
            dict(line.split(": ", 1) for line in stanza.splitlines())
            for stanza in APT_SOURCES.read_text(encoding="utf-8").strip().split("\n\n")
        ]
        common = {
            "Types": "deb", "Components": "main universe", "Architectures": "amd64",
            "Signed-By": "/usr/share/keyrings/ubuntu-archive-keyring.gpg",
        }
        self.assertEqual(actual, [
            {**common, "URIs": "https://archive.ubuntu.com/ubuntu/", "Suites": "noble noble-updates"},
            {**common, "URIs": "https://security.ubuntu.com/ubuntu/", "Suites": "noble-security"},
        ])

    def test_update_and_install_share_a_fail_closed_source_and_state_scope(self):
        body = SCRIPT.read_text(encoding="utf-8")
        for value in [
            "Dir::Etc::sourcelist=$work/ubuntu.sources", "Dir::Etc::sourceparts=-",
            "Dir::State::lists=$work/lists", "Dir::Cache::archives=$work/archives",
            "APT::Update::Error-Mode=any", "Acquire::AllowInsecureRepositories=false",
            "APT::Get::AllowUnauthenticated=false",
        ]:
            self.assertIn(value, body)
        apt_calls = [line for line in body.splitlines() if "/usr/bin/apt-get" in line]
        self.assertEqual(apt_calls, [
            'sudo -n /usr/bin/apt-get "${apt_options[@]}" update',
            'sudo -n /usr/bin/apt-get "${apt_options[@]}" install -y --no-install-recommends patchelf',
        ])
        self.assertNotIn("/etc/apt/", body)

    def test_refuses_a_non_ci_invocation_before_apt(self):
        result = subprocess.run(
            ["bash", str(SCRIPT)], env={"GITHUB_ACTIONS": "false"},
            capture_output=True, text=True, timeout=5, check=False,
        )
        self.assertEqual(result.returncode, 64)
        self.assertIn("disposable Ubuntu 24.04", result.stderr)

    def test_both_workflows_use_helper_before_calling_staging(self):
        for item in ("android-apk-build.yml", "android-ffmpeg-native.yml"):
            with self.subTest(workflow=item):
                workflow = (ROOT / ".github/workflows" / item).read_text(encoding="utf-8")
                helper = "bash tools/install_android_ffmpeg_patchelf.sh"
                staging = "bash tools/stage_android_ffmpeg_jnilibs.sh"
                self.assertEqual(workflow.count(helper), 1)
                self.assertLess(workflow.index(helper), workflow.index(staging))
                self.assertNotIn("apt-get install -y --no-install-recommends patchelf", workflow)
