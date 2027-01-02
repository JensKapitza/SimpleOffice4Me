# Automatische Tests und Abhängigkeitsprüfung

SimpleOffice4Me prüft Pushes und Pull Requests automatisch. Bei Pushes läuft
die vollständige Python-Matrix mit den produktiven Versionen 3.11 und 3.14
sowie experimentell mit 3.15. Pull Requests haben ein eigenes
3.14-Regressionsgate und führen die vollständige Suite zusätzlich unter 3.15
als nicht blockierenden Versuch aus. Installierte Python-Pakete werden mit
`pip-audit` auf bekannte Schwachstellen geprüft. Vorabversionen bleiben
gesperrt; Python 3.10 wird nicht mehr unterstützt. Die
[Runtime-Policy](PYTHON_RUNTIME_SUPPORT.md) beschreibt die Mindestversion.

## Sicherheitsregeln

- Der Workflow besitzt ausschließlich Leserechte auf Repository-Inhalte.
- GitHub Actions sind auf vollständige Commit-SHAs festgelegt.
- Die vollständigen Python-Suiten haben pro Job ein Zeitlimit von 30 Minuten.
  Andere Jobs haben eigene Zeitlimits; das Browser-Gate beispielsweise 45 Minuten.
- Dependabot erstellt nur Pull Requests. Updates werden nicht automatisch
  zusammengeführt.
- Fehlgeschlagene Prüfungen müssen vor einem Release untersucht werden.

Externe GitHub Actions werden mit vollständigen Commit-SHAs festgelegt; ein
Versionskommentar dokumentiert den zugehörigen Upstream-Tag. Ein Regressionstest
prüft alle Workflow-Dateien auf veränderliche Tags oder Branch-Referenzen.
Action-Updates müssen den geprüften SHA und den Kommentar gemeinsam aktualisieren.

Die CI-SBOM-Helfer `packaging` und `defusedxml` werden aus
`requirements-ci-tools.txt` mit SHA-256-Hashes installiert. Android-Workflows
verwenden zusätzlich `requirements-ci-android-wheels.txt` für pip, cibuildwheel
und wheel sowie `requirements-ci-android-apk.txt` für Pillow. Die `.in`-Dateien
sind die lesbaren Eingaben zur Hash-Lock-Erzeugung. Der APK-Host-Pillow-Lock
ist auf Ubuntu x86_64 / CPython 3.14 begrenzt; der Launcher-Prüfschritt
installiert ausschließlich das geprüfte PyPI-Wheel mit SHA-256. Das pip-Bootstrap-Upgrade
in CI wird aus `requirements-ci-pip.txt` mit vollständigen PyPI-Hashes installiert;
damit ist auch der Installer selbst reproduzierbar gepinnt. Ruff in den
Qualitätsprüfungen wird aus `requirements-ci-ruff.txt` mit SHA-256-Hashes
installiert. Browser-Testabhängigkeiten werden für beide Ubuntu-x86_64-
CPython-3.12-CI-Verbraucher aus `requirements-ci-browser.txt` mit SHA-256-Hashes
und ausschließlich als geprüfte Wheels installiert. Dieser Lock ist absichtlich
auf dieses Runner-Ziel beschränkt; Updates müssen passende PyPI-Wheel-Hashes
eintragen und den pip-Download mit `--require-hashes --only-binary=:all:` sowie
den Workflow-Target-Parametern verifizieren. Andere Runner dürfen den Lock erst
nach passender Wheel-/Hash-Prüfung verwenden. Alle Lock-Updates müssen PyPI-
Artefakthashes, `.in`-Eingabedateien und Workflow-Regressionstests gemeinsam
aktualisieren. Die Security-Quick-Wins-Prüfung installiert `pip-audit` und
`bandit` aus `requirements-ci-security-tools.txt` mit SHA-256-Hashes und erlaubt
ausschließlich Wheels. Die lesbare `.in`-Datei hält die gewünschten Scanner-
Versionen fest; `typing-extensions` ist zusätzlich explizit gepinnt, da der
Python-3.12-CI-Runner es als CycloneDX-Abhängigkeit benötigt. Bei Updates sind
Lock, Workflow und Regressionstest gemeinsam zu prüfen. Der optionale
AWS-S3-Kompatibilitätstest installiert AWS CLI aus
`requirements-ci-awscli.txt`; dessen Version 1.46.2 ist für diesen Smoke
hash-gepinnt. AWS CLI v1
befindet sich im Maintenance-Modus und bleibt hier nur für den optionalen Smoke
gegen den isolierten lokalen S3-Endpoint. Versionsupdates müssen alle Workflows,
die sie installieren, durch ihre Pull-Request-Pfadfilter neu anlaufen lassen.
Die Electron-Desktop-CI führt nach `npm ci` auf einem Ubuntu-Runner zusätzlich
`npm audit --audit-level=moderate` gegen `desktop/electron/package-lock.json`
aus. Electron 44.10.0 sowie fast-uri 3.1.9 und undici 7.30.1/6.29.1 beheben
bestätigte Advisories aus den vorherigen Locks 44.3.0, 3.1.8 und 7.30.0/6.29.0;
die festgelegten Versionen wurden gegen OSV geprüft. Damit werden neue moderate
oder schwerere npm-Advisories vor dem plattformübergreifenden Paketbau abgewiesen.
Der am 30.10.2026 veröffentlichte minimatch-DoS-Hinweis wurde am 31.10.2026 durch
ein aktualisiertes Electron-Build-Werkzeug und explizite, kompatibel geprüfte
Overrides für die betroffenen Transitivabhängigkeiten behoben; `npm audit`
meldet für den Desktop-Lock danach keine Findings.
Der Tauri-Lock pinnt Tokio 1.53.3 statt 1.53.2, um RUSTSEC-2026-0386 zu beheben;
die 1.53.3-Abhängigkeitsanforderungen entsprechen 1.53.2. Die Tauri-CI validiert
den Lock mit plattformübergreifenden Builds und `cargo audit`.
Die generischen
Lock-Dateien werden mit pip-tools 7.6.2 und
`pip-compile --generate-hashes --allow-unsafe --strip-extras` aktualisiert; der
Browser-Lock wird gezielt für sein dokumentiertes Ubuntu-x86_64/CPython-3.12-
Target gepflegt und mit dem unten stehenden pip-Download geprüft.

## Lokal prüfen

```bash
python -m pip download --no-deps --require-hashes --only-binary=:all: \
  --platform manylinux_2_17_x86_64 \
  --platform manylinux_2_24_x86_64 \
  --platform manylinux_2_28_x86_64 \
  --platform manylinux1_x86_64 \
  --implementation cp --python-version 3.12 --abi cp312 \
  --dest /tmp/ci-browser-wheel-check \
  -r requirements-ci-browser.txt
python -m pip install --editable ".[security]"
python -m compileall -q app tools
python -m unittest discover -s tests -v
python -m pip_audit
```

Systemprogramme wie Tesseract, Poppler, restic oder rsync werden dadurch nicht
installiert. Tests müssen fehlende optionale Programme kontrolliert behandeln.
Für einen produktiven Betrieb bleiben zusätzlich getestete Sicherungen,
HTTPS, restriktive Dateirechte und die Prüfung der konkreten Systempakete
erforderlich.
