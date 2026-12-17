# Rollenreview für Pull Requests

Die Regel gilt für **alle PRs nach `main`**, auch wenn sie bereits offen
sind, als Entwurf vorliegen oder aus einem anderen Konto bzw. Fork stammen.
Jede der zehn Rollen in [`.agents/AGENTS.md`](../.agents/AGENTS.md) prüft
den **aktuellen Head-Commit** selbst und legt danach einen eigenen Kommentar
im normalen PR-Gespräch ab. Die Rollenprüfungen sind zusätzlich zu CI,
Review und dem Integrationslauf. Ein Ticketkommentar, eine zusammenfassende
Checkliste oder ein grüner Lauf ohne Rollenkommentare zählt nicht.

Beispiel für einen Kommentar zur Rolle `qa` (SHA ersetzen):

```text
<!-- simpleoffice-role-review:v1 role=qa head=0123456789abcdef0123456789abcdef01234567 result=pass -->
Beleg: Mobiler Chromium-Test auf 390 px: Testszenario für den Index, Link zum Lauf
Befund: Gesperrte Funktion bleibt nicht anklickbar; Direktaufruf ohne Recht abgewiesen.
```

- Rollen: `produktleitung`, `markt`, `zahlen`, `ux`, `entwicklung`,
  `qa`, `release`, `sicherheit`, `marketing`, `support`.
- Ergebnisse: `pass`, `not-applicable` oder `blocked`.
  `not-applicable` muss konkret belegen, welchen Teil des Diffs die Rolle
  geprüft hat und warum er nicht in ihren Bereich fällt.
- Immer einen neuen Kommentar für eine Nachprüfung schreiben, statt ältere
  Befunde zu bearbeiten oder zu löschen. Pro Rolle zählt der neueste
  erkennbare Kommentar zur aktuellen SHA. Fehlen Beleg oder Befund, ist der
  Marker sonst fehlerhaft oder laut Zeitstempel nachträglich bearbeitet, bleibt die
  Rolle offen. Fachlich wird ein Blocker nur durch einen neuen,
  nachvollziehbaren Befund zum selben SHA oder eine erneute Prüfung nach
  einem Fix aufgehoben. Technisch sieht der Check nur die jetzt sichtbaren
  Kommentare: Wird ein Blocker gelöscht oder gehen seine Rollen- und
  SHA-Kennung durch eine Bearbeitung verloren, kann ein älterer Pass wieder
  sichtbar zählen. Löschen oder Ändern ersetzt keine fachliche Freigabe.
  Eine manipulationssichere Historie bräuchte eine separate, unveränderbare
  Ablage und ist nicht Teil dieses Checks.
- Akzeptiert wird derzeit GitHub-Benutzer-ID `1228189` (JensKapitza).
  Anzeigename, Handle im Kommentar, Labels und Branch-Namen geben keine
  Berechtigung. Weitere echte Prüferkonten nur über eine geprüfte Änderung
  in der vertrauenswürdigen Basis freigeben. Die zehn Rollen sind fachlich
  getrennt, aber Kommentare können dasselbe GitHub-Konto verwenden.
  Der Workflow prüft Struktur und Herkunft, nicht ob ein Test tatsächlich
  durchgeführt wurde oder fachlich genügt.

## Betrieb und Aktivierung

Der vertrauenswürdige Workflow kommt aus `main`, checkt ausschließlich
seine eigene Basisrevision aus und führt keinen PR-Code mit Schreibrechten
aus. Er verarbeitet geeignete PR-Aktivitäten und Kommentare und schreibt
den Status `agent-role-reviews` auf die aktuelle PR-Head-SHA. Die Übersicht
im Workflow zeigt pro PR fehlende, ungültige oder blockierende Rollen.
Status und Übersicht sind technisch getrennt von normalen CI-Tests:
Ein grüner Workflow-Lauf bedeutet nur, dass die Ergebnisse erfolgreich
geschrieben wurden. Fehlende, ungültige oder blockierende Rollen ergeben
weiterhin den roten Status `agent-role-reviews` auf dem betroffenen PR-Head
und verhindern dessen Freigabe. Scheitert das Prüfen oder Schreiben selbst,
bleibt der Workflow rot und versucht, den PR-Status `error` zu setzen.
Nach einem Push gelten frühere Kommentare nicht mehr. Bei identischer
Head-SHA auf mehreren offenen Main-PRs müssen alle diese PRs die
Prüfung bestehen, da ein GitHub-Commitstatus keinen separaten PR
als Schlüssel verwendet. Status-Schreibvorgänge für dieselbe SHA werden
nacheinander ausgeführt. Beim Schließen oder Wechsel der SHA werden
verbleibende PRs neu geprüft; eine SHA ohne offenen Main-PR verliert
ihre frühere Freigabe.

1. Workflow nach Review in `main` übernehmen. Ein Push nach `main`, der
   den Gate-Workflow oder seinen Python-Prüfer ändert, stößt einmalig die
   Statusprüfung für alle bereits offenen Main-PRs an. Der Lauf erzeugt
   keine Rollenkommentare und erteilt keine pauschalen Freigaben.
   Kontrolle: Ein PR mit fehlenden Rollen muss einen roten Status am
   unveränderten PR-Head bekommen. Falls ein Backfill ausbleibt oder die
   GitHub-Matrixgrenze von 256 verschiedenen Heads überschritten ist, kann
   das autorisierte Konto in jedem betroffenen PR separat exakt
   `/role-review-recheck` schreiben (ohne Parameter oder Codeformatierung).
   Pushes und Kommentare aus dem eingebauten
   `GITHUB_TOKEN` lösen nicht automatisch einen anderen Workflow aus; für
   solche Fälle den Befehl über ein autorisiertes Konto posten.
   Wird ein Main-PR auf einen anderen Zielbranch umgestellt, kann bei
   gleicher SHA der Status eines weiterhin offenen Main-PRs veraltet sein:
   Der Workflow lauscht bewusst nur auf Main-PR-Ereignisse und startet
   keinen Code aus einem anderen Zielbranch. In diesem Fall
   `/role-review-recheck` im **verbliebenen Main-PR** kommentieren. Der
   Workflow berechnet den Status aus den jetzt offenen Main-PRs neu.
   Bei einem veralteten Status nicht mergen; der Integrationslauf prüft
   den aktuellen PR unabhängig davon.
2. Für alle PRs nach `main` nutzt der Integrationslauf den Status und
   prüft vor dem Merge die Rollenkommentare und den unveränderten Head
   nochmals. Ein fehlender Status ist dabei kein Pass. GitHub-Events
   laufen asynchron; nach Comment/Push den neuen Lauf abwarten.
3. **Dieser PR aktiviert keinen repositoryweiten Pflichtcheck und ändert
   keinen GitHub-Branchschutz.** Damit GitHub die Rollenpflicht für alle
   Main-PRs technisch erzwingt, zuerst einen tatsächlich veröffentlichten
   roten und grünen PR-Status sowie einen neuen Head ohne Freigabe
   verifizieren. Danach in
   Settings → Rules → Rulesets (oder Settings → Branches beim klassischen
   Schutz) für `main` `agent-role-reviews` zu den Required status checks
   hinzufügen und die erwartete Quelle festlegen. Das Repository erhält
   keine Autorenausnahme; bestehende Bypass-Berechtigungen beim Aktivieren
   separat prüfen. Bis dahin darf der Integrationslauf fehlende,
   veraltete oder blockierende Rollenbefunde nicht übergehen.
   Bei Bedienung durch GitHub Actions allein sind andere Workflows mit
   `statuses: write` derselben App-Quelle nicht unterscheidbar. Für
   Schutz gegen solche Repository-Schreiber einen separaten GitHub-App-
   Statusgeber oder ein entsprechend geschütztes Required Workflow verwenden.
   Falls später eine Merge Queue aktiviert wird, muss ihr eigenes
   `merge_group`-Verhalten vor Pflichtschaltung mitgetestet werden.

Tests: `python -m unittest -v tests.test_agent_role_review_check`.

## Visueller Nachweis in der Review

Für jeden PR nach `main` prüfen UX und Release den [visuellen Lösungsnachweis](../.agents/AGENTS.md#visueller-lösungsnachweis-für-jeden-pr). Das ist eine dokumentierte Review-Regel, keine zusätzliche automatisierte Branchschutzprüfung. Screenshots oder Skizzen ersetzen keine Tests.
