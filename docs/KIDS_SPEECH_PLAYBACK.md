# Kinder-Vorlesen: lokal erzeugter Ton und manuelle Wiedergabe

Ein erfolgreicher lokaler Sprach-POST ist nicht automatisch erfolgreiche
Wiedergabe. Wenn ein Browser das anschließende `Audio.play()` mit
`NotAllowedError` blockiert, wird nur die lokale Wiedergabe zurückgestellt.
Der bereits empfangene Ton bleibt vorübergehend im vorhandenen Blob/Player
und das Kind kann ausdrücklich **Abspielen** auswählen. Es erfolgt kein
zweiter Sprach-POST. Die App umgeht die Browser-/WebView-Regeln nicht.

Wird die Wiedergabe am zweiten Versuch weiterhin blockiert, erklärt die
Statuszeile das Wiedergabeproblem. Ist dagegen die lokale Sprachausgabe nicht
eingerichtet, deaktiviert oder kann kein Ton erzeugt werden, erscheint
weiterhin die passende Anleitung für Erwachsene; es erscheint kein
unbrauchbarer Abspielknopf.

Stoppen, Zurück, neue Aufgabe/Wiederholen, Seitenwechsel und ausgeblendete
Seite beenden die bisherige Wiedergabe und geben Blob-URLs frei. Der alte
Knopf kann keine neue Anfrage oder Wiedergabe mehr auslösen. Bei
Tastaturaktivierung des Abspielknopfs geht der Fokus kontrolliert zu
**Ton stoppen**, bevor der Abspielknopf ausgeblendet wird. In der Küche führt
**Alter wählen** den Fokus zur zuvor gewählten Altersgruppe zurück, ohne
weiteres Vorlesen oder automatische Spielauswahl.

## Visueller Entwurf / Interaction sketch (kein Screenshot)

```text
Küche / Kitchen
[Nochmal hören / Hear again]    [Ton stoppen / Stop audio]

Dein Ton ist bereit. Tippe auf Abspielen.
Your audio is ready. Tap Play.
                       [ Abspielen / Play ]
                                  │
                       gleicher vorhandener Ton
                       same previously received audio

Echte Sprachausgabe fehlt  →  Hinweis für Erwachsene, kein Abspielknopf
Actual voice unavailable   →  Adult guidance, no playback button
```

English: a successful local synthesized response that is blocked by browser
playback policy offers one explicit Play action on the same Blob/Audio player.
There is no second synthesis request or policy relaxation, and stale audio is
discarded when stopped or replaced. Browser and physical Android acceptance
remain distinct from mock playback lifecycle tests.
