# Cyber Resilience Act (CRA) – technische Akte

Stand: 20.09.2026. Diese Datei ist eine technische Arbeitsgrundlage und keine rechtliche Konformitätserklärung. Das aktuelle technische Review steht in [SECURITY_REVIEW_2026-08-29.md](SECURITY_REVIEW_2026-08-29.md).

## Rechtsgrundlage und Geltung

- [Verordnung (EU) 2024/2847 – EUR-Lex](https://eur-lex.europa.eu/eli/reg/2024/2847/oj)
- [EU-Kommission: Cyber Resilience Act](https://digital-strategy.ec.europa.eu/en/policies/cyber-resilience-act)
- [EU-Kommission: CRA-Meldepflichten](https://digital-strategy.ec.europa.eu/en/policies/cra-reporting)
- Operativer Projekt-Runbook: [CRA-Meldebereitschaft](CRA_REPORTING.md)

SimpleOffice4Me ist eine selbst gehostete Software mit digitalen Elementen. Ob sie im Einzelfall als Produkt auf dem Unionsmarkt bereitgestellt wird und welche Herstellerrolle gilt, ist vor Vertrieb rechtlich zu bewerten. Die volle Anwendung des CRA beginnt am 11.12.2027; die Meldepflichten nach Art. 14 gelten ab 11.09.2026.

## Anforderungen und Umsetzung

| CRA-Thema | Umsetzung im Projekt | Nachweis / offener Punkt |
| --- | --- | --- |
| Sichere Konfiguration und Zugriffsschutz (Anhang I Teil I) | Sitzungsgebundener CSRF-Schutz, persistente kombinierte Konto-/Netz-Drosselung, gleichförmige Passwortprüfung, geschlossenes Self-Signup, opt-in Google-Autoprovisionierung, verschlüsselte OAuth-Tokens, sichere Cookie-Attribute und HTTP-Sicherheitsheader | `app/security_controls.py`, `app/auth.py`, `app/__init__.py`, `static/js/security.js`, Regressionstests |
| Schutz von Vertraulichkeit und Integrität | Dateihashes, Integritätsstatus, revisionssichere Ereignisse, kontrollierte Freigaben und keine automatische Löschung nach Spiegelung | `app/document_store.py`, `app/revision_history.py`, `app/replication_store.py` |
| Schwachstellenbehandlung (Anhang I Teil II) | Sicherheitskontakt, Triage, Behebung, Advisory und Meldeprozess festgelegt | `docs/SECURITY.md`; verantwortliche Herstellerstelle und Erreichbarkeit bei Release eintragen |
| Komponenten-/Abhängigkeitsübersicht | CycloneDX-SBOM aus der installierten Python-Umgebung; zusätzlich Dateiinventar des Browser-JavaScripts | `tools/generate_sbom.py`, Ausgaben `artifacts/sbom.cdx.json` und `artifacts/browser-js-sbom.cdx.json` |
| Sicherheitsupdates und bekannte Schwachstellen | CI führt `pip-audit`, den CRA-Nachweischeck und die SBOM-Erzeugung aus; Pull Requests und Releases erhalten einen Sicherheitscheck | `.github/workflows/ci.yml`, `tools/cra_check.py`, `docs/RELEASE_SECURITY_CHECKLIST.md` |
| Technische Dokumentation und Risikobewertung (Anhang VII) | Dieses Mapping, Architektur-/Betriebsdokumente, Tests und SBOM sind versioniert | Vor formaler Konformitätsbewertung Risikoanalyse, Supportzeitraum, Produktversion und EU-Konformitätserklärung ergänzen |
| Incident-/Vulnerability-Reporting, Art. 14 | Fristen dokumentiert: 24 h Frühwarnung, 72 h Meldung, Abschlussbericht gemäß Vorfallart; interner Runbook definiert Evidenz, Zuständigkeit und Zeitstempel | `docs/CRA_REPORTING.md`; tatsächliche Meldung über die CRA Single Reporting Platform erfolgt organisatorisch, nicht automatisiert durch diese Anwendung |

## Wiederholbare Prüfungen

```bash
python -m pip install -e '.[security]'
python tools/cra_check.py
python tools/generate_sbom.py
python -m pip_audit
python -m unittest discover -s tests -v
```

![Ablaufskizze: Browser- und Python-SBOM vor dem Release validieren](assets/browser-javascript-sbom-flow.svg)

**Browser-JavaScript / Browser JavaScript.** Release und Preview liefern neben der Python-SBOM eine eigene CycloneDX-1.6-SBOM (`*-browser-js-sbom.cdx.json` und `*-browser-js-sbom.cdx.xml`). Sie inventarisiert jede `.js`-, `.mjs`- und `.cjs`-Datei im statischen Webverzeichnis des jeweiligen ausgelieferten Quellstands, auch wenn sie in der Oberfläche nicht aktiv geladen wird. Je Eintrag stehen Repository-Pfad, SHA-256 und vollständiger Commit fest. Bekannte Herstellerquellen und Versionen werden ausgewiesen; für die vendorte jsQR-Datei ist die lokale Dateiversion durch Commit und SHA-256 reproduzierbar, ohne eine nicht belegte Upstream-Version einzutragen.

The browser inventory covers files under `static/` in the matching release checkout. It is not a scan of the final installers, inline scripts, external CDN assets or the internals of bundles, and it does not replace the Python or npm inventories. Both release workflows validate the JSON and XML before checksums or attachment. To reproduce it from a clean checkout:

```bash
python tools/generate_sbom.py --browser-revision "$(git rev-parse HEAD)" \
  --output artifacts/browser-js-sbom.cdx.json --xml-output artifacts/browser-js-sbom.cdx.xml
```

Die SBOM gehört zum jeweiligen Release-Artefakt. Abhängigkeitswarnungen werden vor Release bewertet, dokumentiert und entweder behoben oder mit Risiko, Entscheidung und Termin begründet.

## Behobene technische No-Gos

- Zustandsändernde Browseranfragen konnten ohne an die Sitzung gebundenen Herkunftsnachweis ausgelöst werden.
- Unbegrenzte Login-Versuche ermöglichten Passwort-Raten; die Drosselung liegt nun pro Konto/IP-Kombination und zusätzlich pro Netzquelle persistent in SQLite.
- Nach der Erstinstallation konnten sich weitere Personen selbst registrieren; dies ist jetzt standardmäßig geschlossen.
- Ein beliebiges gültiges Google-Konto konnte automatisch ein lokales Konto erhalten; Autoprovisionierung ist jetzt opt-in.
- Google-OAuth-Tokens lagen im Klartext in SQLite; neue und erneuerte Tokens werden mit der Installationskennung authentifiziert verschlüsselt.
- Logout änderte den Sitzungszustand per GET; im Produkt ist nur noch POST erlaubt.
- Der SBOM-Serienwert war statisch; er wird nun eindeutig aus dem tatsächlichen Komponentenbestand abgeleitet.

Am 21.10.2026 meldete `pip-audit` acht Pillow-Advisories für 12.3.0 mit
13.0.0 als Fix-Version. PR #789 bündelt die Pillow-13.0.0-Aktualisierung für
die verbleibenden CPython-Runtimes, die Entfernung der Python-3.10-Ausnahme und
den nachweisbaren Android-ARM64-APK-Build. Alle acht Befunde sind in
`docs/sbom-vulnerability-findings.json` mit Advisory- und Buildnachweisen
erfasst. Bis der PR in `main` ist, bleiben sie dort Release-Blocker; `pip-audit`
wird nicht unterdrückt.

## Nicht automatisch erfüllbar

CE-Kennzeichnung, EU-Konformitätserklärung, Hersteller-/Bevollmächtigtenangaben, Klassifizierung als wichtiges oder kritisches Produkt, Marktüberwachungskommunikation und die Meldung an die CRA-Plattform sind organisatorische bzw. rechtliche Aufgaben. Sie dürfen nicht allein aus einem erfolgreichen CI-Lauf abgeleitet werden.
