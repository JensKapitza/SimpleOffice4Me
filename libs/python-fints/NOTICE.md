# PyFinTS / python-fints (modified)

Original project: https://github.com/raphaelm/python-fints (Raphael Michel and contributors).
Original license: LGPL-3.0-or-later; see LICENSE.txt and the GPL-3.0 text in the root LICENSE.
Upstream tag v5.0.1, commit `eda20b4fec2e612dc7942234884be2e8c4fe632f`.

SimpleOffice4Me modifications, dated 2026-12-30: replace the TAN challenge HTML sanitizer with escaped plain text and remove the now-unused Bleach dependency; version `5.0.1+simpleoffice.1` identifies the modified distribution. No bank protocol or retry serialization changes. The accompanying source archive contains the full corresponding modified upstream source and license, and `remediation.patch.gz` (decompress with `gzip -dc`) contains the unmodified patch and documents the exact changes. This library remains distributed under LGPL-3.0-or-later, separately from SimpleOffice4Me.

The library is a separate Python distribution: recipients may modify and replace it. From an extracted source archive, build a replacement in an isolated environment with CPython 3.12.16 and setuptools 84.2.1 / wheel 0.48.0 (`SOURCE_DATE_EPOCH=1700000000 python -m pip wheel --no-build-isolation --no-deps .`). Then stop the application and install the replacement wheel using the application's Python (`/opt/simpleoffice4me/.venv/bin/python -m pip install --no-deps --force-reinstall /path/to/your/fints-5.0.1+simpleoffice.1-py3-none-any.whl`). The public interface must remain compatible. The official package hash verifies our distributed copy only; there is no runtime signature lock against recipient replacement. Package upgrades may restore the official distribution. For audit provenance, retain your modified source and wheel hashes.
