# Sicherheits-Checkliste vor Release

- [ ] Versionsnummer, Hersteller-/Kontaktangabe und Supportzeitraum dokumentiert.
- [ ] `python -m unittest discover -s tests -v` erfolgreich.
- [ ] `python tools/cra_check.py` erfolgreich.
- [ ] SBOM mit `python tools/generate_sbom.py` erzeugt und dem Release beigefügt.
- [ ] `python -m pip_audit` ohne unbehandelte kritische Befunde oder mit dokumentierter Risikoentscheidung.
- [ ] Änderungen an Authentifizierung, Freigaben, Import, Backup, externen Schnittstellen und Datenmigration geprüft.
- [ ] Sicherheitsrelevante Änderungen, offene Risiken und Upgrade-Hinweise im Release-Nachweis festgehalten.
- [ ] Öffentliche Registrierung und Google-Autoprovisionierung bleiben deaktiviert oder die begründete Ausnahme ist dokumentiert.
- [ ] HTTPS, Proxy-Vertrauensgrenze, HSTS und widerrufbare DAV-/MCP-Zugänge in der Zielumgebung geprüft.
- [ ] Admin-Inventar aktualisiert; fehlende oder veraltete externe Programme und Betriebssystempakete bewertet.
- [ ] Private Sicherheitsmeldungen erreichen eine dauerhaft überwachte Herstellerstelle; CRA-Meldeverantwortliche sind benannt.
- [ ] Der Ablauf aus `docs/CRA_REPORTING.md` wurde für das Release geprüft; Zeitstempel, Evidenzsicherung und Eskalationsweg sind organisatorisch nutzbar.
- [ ] Falls CRA anwendbar: technische Akte, Risikoanalyse und EU-Konformitätsprozess durch verantwortliche Stelle geprüft.

## Befristete Pillow-Ausnahme / temporary Pillow acceptance

Preview and stable release collectors run a fresh Python audit of the actual
installed SBOM environment. The signed Android build separately audits the
exact embedded Chaquopy Python distribution inventory using the existing
hash-locked security tools after signing-key cleanup. Its
`Android-Python-Audit.json` binds the audit result and complete embedded
inventory to the SHA-256 of the specific signed APK; collectors revalidate that
receipt before including it in the checksums/download archive. This is Python
distribution evidence, not an audit of every JVM/native/OS component.

Both public publishers require the collector's combined audit verdict before
changing GitHub release state. Status 1 can represent only the existing
temporary Pillow finding, never a generic failure; publication must have
enough of the original job runtime budget left before 2026-12-31 23:00 UTC
(2027-01-01 00:00 CET), and each mutation checks the cutoff again. A clean
audit is unaffected. Existing old workflows/tags and remote API operations
already in flight are not retroactively made atomic by this guard. The manual
SMS-import APK is an Actions artifact, not a public GitHub release.

For audit-related pull requests, the existing ARM64 Android build additionally
audits its already built and verified **ephemeral signed release-variant APK**
after the disposable signing key is deleted. This exercises the same locked
Python 3.12 audit and receipt validation without production signing credentials,
changing the Python 3.14 build interpreter, installing the APK, or publishing
a release. Only the exact APK SHA-256, embedded requirement list and audit
receipt are retained in a separate short-lived Actions artifact. An unknown
merge ancestry defaults to auditing; unrelated PRs do not repeat this audit.
