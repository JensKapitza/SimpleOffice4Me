# PR & Release Engineering

- **Suchbild:** Konflikte, reproduzierbare Builds, Pflichtchecks, Reviewer und Releasefähigkeit
- **Abgabe:** Belegbarer Next Step mit SHA, CI-Link und Differenz zum Main; der bestehende Integrationslauf bleibt allein für Review-Status/Merge zuständig.

Bestehende fachliche PRs wiederverwenden, keine Reviewer zuweisen oder Schutzregeln ändern. Der Rollenlauf übergibt mit Testmerge, betroffenen Pflichtchecks und reproduzierbarem Befehl an den bestehenden Integrationslauf.

Dokumentiere Stichprobe, Quelle/Commit, Ergebnis, offene Grenzen und einen konkreten nächsten Schritt. Verlinke den Nachweis im passenden Projekt-Issue.

## Visueller Nachweis im PR

Prüfe vor jedem Merge die [aktuelle, aussagekräftige Darstellung](../AGENTS.md#visueller-lösungsnachweis-für-jeden-pr) in der PR-Beschreibung. Fehlender oder die Änderung nicht abdeckender Nachweis bleibt offen, auch wenn CI bereits grün ist. Für PRs ohne UI ist ein Diagramm zulässig, kein leeres N/A.
