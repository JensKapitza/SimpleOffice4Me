"""Use Ubuntu's canonical archive for the browser job's specific regional mirror entries."""

import re
import sys
from pathlib import Path

_RUNNER_ARCHIVE = re.compile(
    r"(?<!\S)https?://(?:[a-z0-9-]+\.ec2|azure)\.archive\.ubuntu\.com/ubuntu/?(?=\s|$)"
)


def canonical_archive(sources: str) -> str:
    """Replace only complete archive URI tokens in deb822 URIs fields."""
    result = []
    uris = False
    for line in sources.splitlines(keepends=True):
        if line.startswith("URIs:"):
            uris = True
            line = "URIs:" + _RUNNER_ARCHIVE.sub("https://archive.ubuntu.com/ubuntu/", line[5:])
        elif uris and line.startswith((" ", "\t")) and line.strip() and not line.lstrip().startswith("#"):
            line = _RUNNER_ARCHIVE.sub("https://archive.ubuntu.com/ubuntu/", line)
        else:
            uris = False
        result.append(line)
    return "".join(result)


def canonical_mirror_list(sources: str) -> str:
    """Replace only the leading known regional archive URI in APT mirror-list entries."""
    result = []
    for line in sources.splitlines(keepends=True):
        start = len(line) - len(line.lstrip(" \t"))
        match = _RUNNER_ARCHIVE.match(line, start)
        if match:
            line = line[:start] + "https://archive.ubuntu.com/ubuntu/" + line[match.end():]
        result.append(line)
    return "".join(result)


if __name__ == "__main__":
    mirror_list = sys.argv[1] == "--mirror-list"
    rewrite = canonical_mirror_list if mirror_list else canonical_archive
    sys.stdout.write(rewrite(Path(sys.argv[2] if mirror_list else sys.argv[1]).read_text(encoding="utf-8")))
