# Font Awesome schrittweise entfernen

Sichtbare, lokalisierte Bezeichnungen tragen die Bedienung und den Status. Grafiken können entfallen, sobald ihre Funktion nicht mehr von der Schriftdatei abhängt.

## Reversible Abschaltprobe

Nur mit einer frischen lokalen Browser-Testinstanz und synthetischen Konten/Daten ausführen. Das Skript registriert einen Test-Admin, sammelt HTML/Screenshots und führt bestehende Testaktionen aus. Nicht gegen eine produktive Installation ausführen.

```bash
BROWSER_FONT_AWESOME_OFF=1 \
BROWSER_SCREENSHOT_DIR=test-results/browser-no-font-awesome \
python tests/browser/manual_screenshot_smoke.py
```

Wird die Variable weggelassen, läuft der unveränderte Standardtest. Nur der primäre Testbrowser ersetzt lokale Font-Awesome-CSS-Antworten durch leeres CSS. Bootstrap, Anwendungs-CSS und Server bleiben unverändert. `summary.json` nennt den Modus und die Zahl der ersetzten Stylesheet-Antworten; null Treffer lassen den Probe-Lauf fehlschlagen. Separate Peer-Browser und native Clients sind durch diese Option nicht abgedeckt.

## Gehostete Abschaltprobe

PR #1840 aus demselben Repository erhält automatisch einen zusätzlichen Job „Browser all-pages rehearsal without Font Awesome“. Alle anderen PRs behalten den bisherigen einzelnen Browser-Test. Bei manuellem Start des vorhandenen Browser-Workflows kann die zweite Variante über `font_awesome_rehearsal` zugeschaltet werden; der gewöhnliche Test läuft immer weiter.

Der zusätzliche Job prüft exakt den PR-Kopf. Im zusätzlich benannten Artefakt `browser-peer-to-peer-…-without-font-awesome` stehen die geprüfte Revision in `tested-commit.txt` und der Nachweis der deaktivierten CSS in `summary.json` (`font_awesome_off=true`, `font_awesome_css_replaced > 0`). Erst die Kombination mit Crawl-Ergebnis und Layoutprüfung belegt die Abschaltprobe. Keine Änderung an der Auslieferung, an Berechtigungen oder am Branch-Schutz.

## Reihenfolge vor dem Entfernen

1. Semantische Markierungen, dynamische Aktionen und kompakte/mobile Darstellungen zuerst prüfen. In normaler Darstellung und mit erzwungenen Farben muss der Zustand eindeutig und das Bedienelement sichtbar/benannt sein.
2. Dekorative `i`-Elemente nur dann gruppenweise entfernen, wenn benachbarter sichtbarer Text dieselbe Funktion trägt und keine CSS-/JS-Hooks darauf angewiesen sind. Nach dynamischen Jinja-Klassen und per JS erzeugtem DOM separat suchen; ein reiner Textgrep ist nur die Ausgangsliste.
3. Standard-Crawl und Abschaltprobe gegeneinander prüfen. Repräsentative schmale und breite Seiten, Tastaturpfade und Screenshots sichten; Browser-Routen allein decken keine fachlichen Zustände ab. Erst dann das gemeinsam geladene Stylesheet deaktivieren.
4. Nicht mehr benötigte Vendor-Dateien erst in einem separaten Schritt löschen. Packaging, SBOM, Lizenzen und Benchmarks prüfen: Die alten Font-Awesome-5.15.3-Metadaten werden als PhasePack-Testeingabe verwendet und sind kein Nachweis eines aktiven Browser-Imports.

Ausgangsmessung in diesem PR: 380 wörtliche Stil-/Icon-Paare in 78 Templates und drei JS-Dateien nach diesem Teilpaket. Dynamisch zusammengesetzte Klassen sind nicht in dieser Zahl enthalten. Der komplette Crawl im Abschaltmodus ist noch nicht bestätigt.
