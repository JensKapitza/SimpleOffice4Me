# Integrierten Main-Stand durch die Rollen prüfen

Dieser Ablauf prüft **das Ergebnis auf `main`**. Er ergänzt die verpflichtende
[Vorabprüfung auf PR-Head](agent-role-review-gate.md), ersetzt sie aber nicht.
Die Anwendung bleibt benutzbar. Ein fehlender Rollenbefund hält weder laufende
Installationen noch Merges oder die Vorschau zusätzlich an. Normale
CI-, Merge-, Sicherheits- und Vorschau-Regeln bleiben unverändert.

## Runde bearbeiten

Das [Projektregister #1706](https://github.com/JensKapitza/SimpleOffice4Me/issues/1706)
enthält den aktiven Bereich als zwei vollständige SHAs zwischen den Markern
`main-role-audit:start` und `main-role-audit:end`.

1. **Bereich festlegen:** Basis ist der letzte vollständig geprüfte Main-Stand,
   Prüfziel ein konkreter, integrierter Main-Commit. Bei der Erstrunde ist die
   Startreferenz kein behauptetes früheres Rollen-Okay. Beide Commits müssen im
   Verlauf des aktuellen Main liegen.
2. **Prüfbereich abarbeiten:** Jede der zehn [Rollen](../.agents/AGENTS.md)
   liest aus ihrer Perspektive den Diff der integrierten Änderungen, die
   betroffenen PRs und tatsächliche Testbelege. Der bestehende Rollentakt
   priorisiert diese Prüfung und führt weiterhin genau eine Rolle pro Lauf aus.
   CI allein ersetzt keine Prüfung.
3. **Folgearbeit benennen:** Ein tragfähiger Stand mit einem nicht blockierenden
   Verbesserungsvorschlag kann mit einem bestehenden Issue aus dem Projekt
   abgenommen werden. Echte Blocker bleiben offen und gehen sofort in die
   priorisierte Bearbeitung. Sensible Sicherheitsdetails bleiben privat.
4. **Weiterrollen:** Erst mit zehn belegten Prüfungen ohne Blocker wird das
   Prüfziel zur neuen Basis. Neue Merges verschieben das Prüfziel nicht
   automatisch. Wenn der eingefrorene Stand einen echten Blocker enthält und
   dessen Fix in Main ist, einen neuen Prüfbereich **mit derselben zuletzt
   bestätigten Basis** eröffnen, den vorherigen Blocker samt Ticket im Register
   belassen und alle Rollen für das neue Ziel erneut prüfen. Kein altes Okay
   stillschweigend übertragen.

### Eigenen Befund auf #1706 ablegen

Erste Zeile exakt wie im Beispiel, mit den zwei echten SHAs und der eigenen
Rolle. Darunter jeweils genau eine Zeile `Beleg:` und `Befund:`;
eine zusätzliche Datums- oder Kontextzeile ist erlaubt. Die Ergebnisse lauten
`pass`, `not-applicable` (konkret begründet), `improvement` oder `blocked`.

~~~text
<!-- simpleoffice-main-role:v1 role=qa base=0123456789abcdef0123456789abcdef01234567 head=fedcba9876543210fedcba9876543210fedcba98 result=improvement -->
Beleg: Den gehosteten Browsertest für den integrierten Stand und die mobile Ansicht geprüft.
Befund: Bedienablauf bestätigt; eine zusätzliche Hilfeseite wäre nützlich, blockiert den Ablauf aber nicht.
Tickets: #123
~~~

`improvement` braucht eine Zeile `Tickets:` mit bis zu fünf bestehenden
Issues im aktuellen Repository, getrennt durch Leerzeichen. Das Sammel-Issue
selbst ist kein Verbesserungsticket. `blocked` bleibt auch ohne öffentliche
Ticketreferenz ein Blocker, etwa wenn zuerst eine vertrauliche Meldung nötig
ist; eine bekannte Referenz soll separat genannt werden. Immer neu kommentieren
statt frühere Befunde zu editieren. Technisch wird der neueste erkennbare,
unveränderte Befund pro Rolle und exaktem Bereich vom für die PR-Rollen bereits
zugelassenen GitHub-Konto ausgewertet. Das ist keine manipulationssichere
Historie: Ein gelöschter oder bis zur Unkenntlichkeit editierter Befund kann
nicht aus sichtbaren Kommentaren wiederhergestellt werden. Fachlich gelten
markierte Blocker weiter, bis ein neuer Nachweis tatsächlich entlastet.

## Bericht ansehen

In GitHub Actions **Main role audit report → Run workflow → main** wählen.
Der manuelle Lauf liest nur Commits, Issues und Kommentare und gibt eine
Zusammenfassung mit Beleg- und Ticketlinks aus. Kein GitHub-Status wird
geschrieben und nichts automatisch freigegeben. Kein automatischer
Zusatzlauf bei jedem Push: Der vorrangige Rollentakt pflegt #1706, der
separate Bericht ist bei Bedarf abrufbar. Die Zusammenfassung unterscheidet
`OFFEN`, `BLOCKIERT` oder `OK`. Sie zählt valide Befunde einschließlich
Blockern als **dokumentiert**. Nur `pass`, `not-applicable` und `improvement`
sind **akzeptabel**; Blocker und gegebenenfalls ungültige aktuelle Befunde
werden separat gezählt. Der Bericht weist auch darauf hin, wenn sich Main
seit dem geprüften Ziel weiterbewegt hat. Ein Lesefehler liefert keinen Bericht und wird nur als
Fehler des manuellen Berichtslaufs ausgewiesen.

Im Checkout von Main mit einem bereits eingerichteten `GH_TOKEN` für
Repository-Lesezugriff können Betreibende den gleichen Bericht ohne Actions
abrufen:

~~~bash
python3 -m tools.report_main_role_audit
~~~

Die Auswertung prüft GitHub-Herkunft, Umfang und Aufbau, nicht die Qualität
des Belegs. Sie erzeugt keine Rollenmeinungen, speichert keine neuen
Rollenkommentare und bestätigt nicht eigenständig einen Rollout.
