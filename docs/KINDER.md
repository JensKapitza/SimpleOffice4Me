# Kinderbereich

Über das Menü **Kinder** gelangt man zur Kinder-Übersicht mit allen Angeboten:
Zuordnungsspiel, Zählspaß, Silben klatschen, Ausmalwand, kurze Spielpause,
Lernspiele und Labyrinth. Es gibt bewusst kein Untermenü; jede Kinderseite
zeigt dieselbe einfache Navigation mit Rückweg zur Übersicht. Die Ausmalwand
bietet Figuren sowie Vorlagen für Buchstaben und Zahlen. Zeichnungen werden im
angemeldeten Konto gespeichert und lassen sich dort auf einem weiteren Gerät
derselben Instanz wieder öffnen.

Die Lernspiele reichen von Vorschule bis Klasse 5. Aufgaben umfassen unter
anderem Zählen, Wörter, Richtungen, Gegenstandssuche, Verkehrsregeln und Logik.
Deutsch fragt auf Deutsch, Englisch fragt auf Englisch — unabhängig von der
eingestellten Bedienoberflächensprache. Die Lösungsansage spielt jeden Clip
genau einmal; Browsersprachen dienen nur als Ersatz, bevorzugt vom Gerät.
Die Spielpause bietet kurze Runden ohne Zeitdruck. In den Lernspielen können
Hörhinweise über die verfügbaren Gerätestimmen oder mitgelieferte Audiodateien
abgespielt werden. Unter **Strom sicher erkennen** gibt es einen eigenen
Einstieg in elektrische Sicherheit. Das Labyrinth hat zusätzlich einen
**Tipp-Modus**: Statt der Pfeile wird der eingeklammerte Buchstabe über die
Tastatur oder das Buchstabenfeld eingetippt; ein falscher Buchstabe führt
einen Schritt in die falsche Richtung, wo es keine gibt, bleibt die Figur
stehen. Mit dem letzten Buchstaben ist die Runde geschafft. Das Labyrinth
passt sich der Bildschirmgröße an.

Mit **Spiel per QR-Code öffnen** wird ein Link zur gewählten Aktivität erzeugt.
Das zweite Gerät braucht Zugriff auf dieselbe Instanz und ein angemeldetes
Konto. Der Link enthält die Spielauswahl. Spielstand und Punkte bleiben im
Browser. Zeichnungen findet man nach der Anmeldung in der Ausmalwand.

Adressen wie `127.0.0.1` funktionieren nur auf dem Gerät, auf dem die App läuft.
Für einen Scan mit dem Handy die Spielseite über eine erreichbare LAN- oder
HTTPS-Adresse öffnen. [LAN-Proxy einrichten](DESKTOP_LAN_PROXY_SCREEN_VIEWER.md)

## Neue Spiele und Kids-Modus

Die **Kinder-Übersicht** (`/kids`) zeigt alle Angebote als große Symbolkarten
und ist ohne Lesekenntnisse bedienbar. Neu sind das **Zuordnungsspiel**
(Farben, Formen, Tiere und Tiergeräusche für 2- bis 3-Jährige), der
**Zählspaß** (Mengen und Zahlen bis 10 für 4- bis 5-Jährige) und das
**Silben klatschen** (Silben klatschen, zählen und Reime für die Vorschule).
Alle drei Spiele laufen vollständig offline im Browser, sprechen jede Aufgabe
vorzugsweise mit einer geräteeigenen Stimme und kennen weder Zeitdruck noch
Bestrafung.

Neu ist außerdem **„Sicher in der Küche – Herd ausschalten“** für 2- bis
10-Jährige: Ein realistischer Elektroherd mit vier Platten, Knöpfen mit
0-Stellung, Backofen und Topf wird Schritt für Schritt ausgeschaltet – mit
2 bis 3 Jahren in einem Schritt, mit 8 bis 10 Jahren als kleine
Küchenprüfung (Herd aus, Platte abkühlen lassen, Topfgriffe nach innen,
Erwachsenen holen). Das Spiel kennt nur positives Feedback: Der richtige
Schritt wird gelobt und leuchtet auf, jede andere Berührung führt freundlich
zum nächsten Schritt. Fehler werden nicht hervorgehoben, nicht gezählt und
nicht bestraft.

Alle Kinderseiten laufen im **Kids-Modus**: Statt der vollständigen Navigation
sehen Kinder nur Angebote für Kinder. Der Weg zurück für Erwachsene führt über
**Erwachsene** und eine einfache Rechenaufgabe. Spielstände bleiben im Browser;
es werden keine Nutzungsprofile angelegt.

## Vorgespeicherte Spielstimmen

Zuordnungsspiel, Zählspaß und Silbenspiel sprechen mit vorgespeicherten,
gut verständlichen Audiodateien aus der App. Die Browsersprachausgabe dient
nur als Ersatz, bevorzugt mit geräteeigenen Stimmen. Neue Wörter werden über
`tools/generate_kids_game_audio.py` vertont (siehe
`static/audio/kids/games/README.md`).
