"""Keep the runner mirror workaround scoped to Ubuntu archive URIs."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.ci_ubuntu_browser_sources import canonical_archive, canonical_mirror_list


class UbuntuBrowserPackageSourcesTests(unittest.TestCase):
    def test_exact_mirror_tokens_are_replaced_without_changing_trust_or_suites(self):
        base = (
            "Types: deb\n"
            "URIs: http://us-east-1.ec2.archive.ubuntu.com/ubuntu "
            "https://us-west-2.ec2.archive.ubuntu.com/ubuntu/\n"
            "Suites: noble noble-updates noble-backports\n"
            "Components: main restricted universe multiverse\n"
            "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n"
            "\nTypes: deb\nURIs: http://security.ubuntu.com/ubuntu/\n"
            "Suites: noble-security\n"
        )
        expected = base.replace(
            "http://us-east-1.ec2.archive.ubuntu.com/ubuntu https://us-west-2.ec2.archive.ubuntu.com/ubuntu/",
            "https://archive.ubuntu.com/ubuntu/ https://archive.ubuntu.com/ubuntu/",
        )
        self.assertEqual(expected, canonical_archive(base))
        self.assertEqual(expected, canonical_archive(expected))

    def test_other_urls_comments_and_non_archive_paths_are_not_rewritten(self):
        source = (
            "# URIs: http://us-east-1.ec2.archive.ubuntu.com/ubuntu/\n"
            "URIs: https://us-east-1.ec2.archive.ubuntu.com.example.test/ubuntu/\n"
            "URIs: https://us-east-1.ec2.archive.ubuntu.com/ubuntu/other\n"
            "URIs: https://archive.ubuntu.com/ubuntu/\n"
            "Extra: http://us-east-1.ec2.archive.ubuntu.com/ubuntu/\n"
        )
        self.assertEqual(source, canonical_archive(source))

    def test_azure_archive_changes_in_only_allowed_uri_positions(self):
        azure = "http://azure.archive.ubuntu.com/ubuntu"
        canonical = "https://archive.ubuntu.com/ubuntu/"
        untouched = (
            "URIs: https://azure.archive.ubuntu.com.example.test/ubuntu/\n"
            "URIs: https://azure.archive.ubuntu.com/ubuntu/other\n"
            "URIs: https://security.ubuntu.com/ubuntu/\n"
            "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n"
        )
        self.assertEqual(f"URIs: {canonical}\n{untouched}", canonical_archive(f"URIs: {azure}\n{untouched}"))
        self.assertEqual(
            f"# {azure}\n  {canonical}\tpriority:7\n{untouched}",
            canonical_mirror_list(f"# {azure}\n  {azure}\tpriority:7\n{untouched}"),
        )

    def test_cli_changes_a_continued_uri_without_modifying_input(self):
        source = "URIs: https://archive.ubuntu.com/ubuntu/\n http://eu-west-1.ec2.archive.ubuntu.com/ubuntu/\n"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "ubuntu.sources"
            path.write_text(source, encoding="utf-8")
            output = subprocess.run(
                [sys.executable, "-m", "tools.ci_ubuntu_browser_sources", str(path)],
                check=True, capture_output=True, encoding="utf-8",
            ).stdout
            self.assertEqual(source, path.read_text(encoding="utf-8"))
        self.assertEqual("URIs: https://archive.ubuntu.com/ubuntu/\n https://archive.ubuntu.com/ubuntu/\n", output)

    def test_runner_mirror_list_cli_preserves_priorities_and_other_entries(self):
        source = (
            "# http://us-west-2.ec2.archive.ubuntu.com/ubuntu/\n"
            "http://us-west-2.ec2.archive.ubuntu.com/ubuntu/\tpriority:1\n"
            "https://archive.ubuntu.com/ubuntu/ priority:2\n"
            "https://security.ubuntu.com/ubuntu/ priority:3\n"
            "https://us-west-2.ec2.archive.ubuntu.com.example.test/ubuntu/\n"
            "https://us-west-2.ec2.archive.ubuntu.com/ubuntu/other\n"
        )
        expected = source.replace(
            "http://us-west-2.ec2.archive.ubuntu.com/ubuntu/\tpriority:1",
            "https://archive.ubuntu.com/ubuntu/\tpriority:1",
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "apt-mirrors.txt"
            path.write_text(source, encoding="utf-8")
            command = [sys.executable, "-m", "tools.ci_ubuntu_browser_sources", "--mirror-list", str(path)]
            result = subprocess.run(command, capture_output=True, encoding="utf-8")
            self.assertEqual(0, result.returncode)
            self.assertEqual(expected, result.stdout)
            self.assertEqual(source, path.read_text(encoding="utf-8"))
            path.write_text(result.stdout, encoding="utf-8")
            self.assertEqual(expected, subprocess.check_output(command, encoding="utf-8"))
