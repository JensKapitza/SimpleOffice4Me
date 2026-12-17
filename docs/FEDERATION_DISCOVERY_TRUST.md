# Federation Discovery und Vertrauen

SimpleOffice4Me trennt vier Dinge strikt voneinander:

1. **Discovery**: Ein Peer wurde gefunden.
2. **Prüfung**: Die Identität/Fingerprint wurde geprüft.
3. **Vertrauen**: Diese Instanz entscheidet lokal, ob sie dem Peer vertraut.
4. **Berechtigungen**: Dokumente, Kontakte, Kalender, Aufgaben usw. bleiben in der bestehenden Peer-Policy separat freizugeben.

Ein gefundener Peer wird deshalb standardmäßig als **bekannt, aber nicht geprüft** gespeichert und nicht automatisch aktiviert.

## Discovery-Wege

- **WLAN/LAN**: Benutzerstart über „Netzwerk scannen“. Ohne Vorgabe werden private RFC1918-IPv4-Netze der lokalen Instanz als `/24` geprüft. Für Docker/Podman kann im UI ausdrücklich ein vom Container erreichbares RFC1918- oder RFC6598-CIDR angegeben werden. Ein Scan ist auf maximal vier Netze, Präfix `/22` oder kleiner und insgesamt 1024 Hosts begrenzt. Standardport ist 8080. Abgerufen wird nur der Federation-Well-Known-Endpunkt. Gefundene Peers werden deaktiviert als `KNOWN_UNVERIFIED` gespeichert.
- **Land**: Abfrage konfigurierter Bootstrap-/Directory-Peers mit ISO-Ländercode, z. B. `DE`.
- **IP / Hostname / URL**: Direkter Abruf des Federation-Well-Known-Endpunkts. Host/IP mit Port, HTTP(S)-Basis-URL und ein sicherer Reverse-Proxy-Basispfad sind zulässig. Fehlt das Schema, wird zunächst HTTPS und bei einem Transportfehler anschließend HTTP geprüft. Explizites HTTPS wird nicht herabgestuft; die TLS-Zertifikatsprüfung bleibt aktiv. Query, Fragment und eingebettete Zugangsdaten sind unzulässig. Auch leere Benutzerinformationen oder Ports, fehlerhafte IPv6-Klammerung und interne Leer- oder Steuerzeichen werden abgewiesen, statt stillschweigend eine andere Adresse zu erzeugen. Explizit eingegebene RFC1918- und RFC6598-Adressen (z. B. `100.110.89.7:8765`) sind für den manuellen lokalen/VPN-Weg zulässig.
- **E-Mail**: Die normalisierte E-Mail wird lokal mit SHA-256 gehasht. Nur der Hash wird als Rendezvous-Lookup übertragen.
- **QR-Code**: Das öffentliche Peer-Profil wird als `sofp://peer/...` ausgetauscht. QR-Import bedeutet zunächst nur `KNOWN_UNVERIFIED`.
- **Ton**: Eine Seite sagt pro Klick genau eine Geräte-Endpunkt-URL per Ultraschall/hörbar an (max. 128 Bytes Nutzdaten, kein Beacon). Die hörende Seite prüft die Ansage lokal (nur IPv4-Literal aus RFC1918/RFC6598/Loopback mit Port, ohne Pfad/Query/Zugangsdaten) und füllt sie ins Direkt-Formular; der Netzabruf braucht einen ausdrücklichen Klick. Es reisen nie Identitäten, Tokens oder Schlüssel per Ton; danach gilt derselbe Ablauf wie bei manueller Direkteingabe (inaktiver Peer, kein Trust).

Es findet bewusst **kein flächendeckender Internet-Portscan** statt. Automatische LAN-Discovery bleibt auf lokal erkannte `/24`-Netze begrenzt; zusätzliche Netze müssen ein Administrator ausdrücklich als RFC1918/RFC6598-CIDR angeben und sie bleiben mengenmäßig begrenzt. Land-Discovery läuft über Bootstrap-/Directory-Knoten.

## Protokoll- und Feature-Kompatibilität

Das öffentliche Discovery-Profil enthält zusätzlich zur Identität eine versionierte Kompatibilitätsbeschreibung:

- `application.name` und `application.version` dienen nur der Diagnose;
- `federation.name = simpleoffice-federation`;
- `federation.min_version` und `federation.max_version` beschreiben den unterstützten Protokollbereich;
- `features` versioniert Chat, Dokumente, Kontakte, Kalender und Aufgaben einzeln.

Die aktuelle Mindestvoraussetzung ist **Federation-Protokoll v1**. Eine Funktion gilt nur dann als bestätigt kompatibel, wenn der Federation-Protokollbereich kompatibel ist und die Gegenstelle eine unterstützte Feature-Version meldet. Eine alte Gegenstelle ohne diese Metadaten wird als **Kompatibilität unbekannt** behandelt, nicht automatisch als kompatibel oder inkompatibel.

Das Ergebnis wird beim Discovery-Lauf lokal als letzter Kompatibilitätsstand gespeichert und in der Peer-Tabelle angezeigt. Es ändert weder `KNOWN_UNVERIFIED`, Trust noch Datenrechte. Chat oder Datenaustausch werden dadurch also nicht automatisch freigeschaltet.

## Verifikationszustände

- `KNOWN_UNVERIFIED`
- `VERIFIED_ONE_WAY`
- `VERIFIED_MUTUAL`
- `VERIFIED_IN_PERSON`
- `VERIFIED_ADMIN`

Eine persönliche QR-Prüfung kann `VERIFIED_IN_PERSON` setzen, ohne Vertrauen zu vergeben. Dadurch ist „ich kenne dich“ nicht gleichbedeutend mit „ich vertraue dir“.

## Vertrauen

Trust ist **gerichtet**. `A -> B` erzeugt niemals automatisch `B -> A`.

Trust-Level:

- `NONE`
- `LOW`
- `NORMAL`
- `HIGH`

Weitergabe pro Beziehung:

- `DIRECT_ONLY`: Standard. Die Beziehung wird nicht exportiert.
- `RECOMMENDATION_ONLY`: Andere Peers dürfen die Beziehung als Hinweis sehen, aber daraus entsteht kein automatisches Vertrauen.
- `TRANSITIVE`: Darf als Web-of-Trust-Hinweis verwendet werden. `max_hops` ist auf 0–2 begrenzt.

Importierte Trust-Hinweise bleiben Empfehlungen. Nur eine lokale Entscheidung erzeugt lokalen Trust.

## Directory-Privacy

Ein Directory veröffentlicht nur Peers, die sich **explizit registriert** haben. Peers, die lokal per WLAN, QR, direkter URL oder fremdem Directory gefunden wurden, werden nicht automatisch weiterveröffentlicht.

## NAT und Vermittlung

Für NAT-Situationen gibt es einen kurzlebigen Rendezvous-Signalkanal. Er kann
Verbindungsangebote bzw. erreichbare Endpunkte zwischen zwei Peers vermitteln.
Der Vermittlungsknoten akzeptiert nur peer-spezifisch authentifizierte Absender
und nur Empfänger, die dort ausdrücklich konfiguriert und aktiviert sind. Pro
Absender dürfen höchstens 100 nicht abgeholte Nachrichten mit jeweils maximal
16 KiB JSON-Payload warten. Nachrichten laufen nach spätestens einer Stunde ab
und werden nur einmal ausgeliefert. Der Kanal erteilt weder Trust noch
Capabilities und ist kein dauerhafter Datei-Relay.

Die Nutzung eines konfigurierten Peers als Rendezvous-Relay ist auf der
aufrufenden Instanz zusätzlich standardmäßig deaktiviert. Ein Administrator
muss im vorhandenen Peer-Editor **„Diesen Peer ausdrücklich als
Rendezvous-Relay verwenden“** einschalten. Ein allgemein aktiver Peer oder ein
früher erfolgreicher Datentransfer reicht nicht aus. Der Status wird in der
Peer-Liste als `Relay freigegeben` oder `Relay aus` angezeigt. Das Abschalten
stoppt weitere Sende- und Abrufversuche sofort; wartende Nachrichten auf der
Gegenstelle laufen weiter nach ihrer begrenzten TTL ab.

Der isolierte Docker-Smoke-Test prüft den Betriebs- und Recovery-Pfad mit zwei
frischen Peers und einem eigenen Vermittlungsknoten: Ohne Opt-in wird der
Relay-Aufruf lokal abgewiesen. Nach beidseitigem Opt-in sendet Peer A eine
kurzlebige Nachricht über den Relay an Peer B. Der Relay und Peer B werden neu
gestartet; anschließend holt Peer B die Nachricht genau einmal ab. Danach wird
das Opt-in auf beiden Peers widerrufen und die lokale Sperre erneut geprüft.
Das ist ein reproduzierbarer Container-Nachweis, aber keine externe LAN-,
Last-, Langzeit- oder Hardware-Abnahme.

TURN ist nicht Voraussetzung. TURN ist erst sinnvoll, wenn eine spätere WebRTC-/UDP-Verbindung echte NAT-Traversal-Unterstützung benötigt. Für normale SOFP-Verbindungen bleiben HTTPS/WebSocket-Rendezvous oder ein gezielter Relay-Dienst einfacher.

## Wichtige Umgebungsvariablen

- `SIMPLEOFFICE_FEDERATION_TOKEN` – bestehende Federation-Authentifizierung.
- `SIMPLEOFFICE_FEDERATION_PEER_ID` – stabile lokale Peer-ID.
- `integrations.federation_public_url` – persistente Admin-Einstellung für die von anderen Peers erreichbare Basis-URL veröffentlichter Profile/QR. Ein sicherer Reverse-Proxy-Basispfad ist zulässig, z. B. `https://office.example/simpleoffice`; Zugangsdaten, Query und Fragment sind verboten. `SIMPLEOFFICE_FEDERATION_PUBLIC_URL` ist ein Legacy-Startwert bis zur ersten Speicherung. Leer nutzt der direkte Well-Known-Aufruf die angesprochene Adresse; QR-/Directory-Publikation ohne Request-Kontext benötigt eine konfigurierte URL.
- `SIMPLEOFFICE_FEDERATION_LABEL` – Anzeigename.
- `integrations.federation_profile_country` – persistentes ISO-3166-Alpha-2-Land des lokalen öffentlichen Profils; leer = nicht angegeben. `SIMPLEOFFICE_FEDERATION_COUNTRY` dient nur bis zur ersten Speicherung als Legacy-Startwert.
- `SIMPLEOFFICE_FEDERATION_FINGERPRINT` – öffentlicher Fingerprint der Instanz/Identität.
- `SIMPLEOFFICE_FEDERATION_BOOTSTRAP_URLS` – kommaseparierte Directory-/Bootstrap-URLs.
- `integrations.federation_public_directory_enabled` – Admin-Einstellung für öffentliche Leseabfragen des Directorys; standardmäßig deaktiviert. `SIMPLEOFFICE_FEDERATION_PUBLIC_DIRECTORY=1` ist nur ein Legacy-Opt-in bis zur ersten Speicherung. Registrierung/Rendezvous bleiben authentifiziert.
- `SIMPLEOFFICE_FEDERATION_ALLOW_PRIVATE_TARGETS=1` – erlaubt bei Hostnamen/DNS bewusst private Ziele für LAN/VPN. Explizit eingegebene RFC1918-/RFC6598-IPv4-Literale benötigen dieses globale Opt-in nicht; Link-Local und reservierte Ziele bleiben gesperrt.
- `SIMPLEOFFICE_FEDERATION_ALLOW_LOOPBACK=1` – erlaubt Loopback-Ziele für lokale Entwicklung/Integrationstests. Standardmäßig ist Loopback gesperrt.
- `SIMPLEOFFICE_FEDERATION_LAN_ADDRESS` – optional eine oder mehrere kommaseparierte lokale IPv4-Adressen, falls die aktive Host-/LAN-Adresse nicht automatisch erkannt wird. In Containern ist das nicht automatisch die Docker-Bridge-Adresse, die andere Geräte erreichen können.
- `SIMPLEOFFICE_FEDERATION_LAN_PORTS` – optionale zusätzliche lokale SimpleOffice-Ports; maximal vier Ports werden geprüft.
- Die **Scan-Basis / CIDR** wird im Admin-UI pro Scan angegeben, wenn die automatische Netzerkennung wegen Docker/Podman, Routing oder VPN nicht zum gewünschten Netz führt.
- `SIMPLEOFFICE_FEDERATION_AUTOSCAN_COUNTRY` und `SIMPLEOFFICE_FEDERATION_AUTOSCAN_SECONDS` sind Legacy-Startwerte bis zu einer gespeicherten Admin-Einstellung.
- Land und Intervall lassen sich unter **Admin → Einstellungen → Integrationen & Dienste → Föderationssuche** konfigurieren. Ein leeres Land deaktiviert den automatischen Land-Scan; Änderungen am Land oder Intervall werden nach einem Neustart des Webprozesses wirksam. Der Standard ist deaktiviert und 21.600 Sekunden (6 Stunden); das Intervall muss zwischen 3.600 und 604.800 Sekunden liegen.
- Die öffentliche Directory-Abfrage lässt sich separat unter **Admin → Einstellungen → Integrationen & Dienste → Öffentliches Federation-Verzeichnis** aktivieren. Sichtbar werden nur explizit publizierte öffentliche Profile; ein Opt-in aktiviert weder neue Registrierungen noch Trust oder Rendezvous.
- Das optionale Land des lokalen Profils lässt sich unter **Admin → Einstellungen → Integrationen & Dienste → Öffentliches Federation-Instanzprofil** setzen. Es ist nur öffentliche Metadaten; die leere Standardeinstellung veröffentlicht kein Land.
- Die öffentliche Profil-Basis-URL lässt sich unter **Admin → Einstellungen → Integrationen & Dienste → Öffentliche Federation-Profil-URL** setzen. Sie wird an andere Peers veröffentlicht; nur von dir kontrollierte, für die vorgesehenen Peers erreichbare Adressen eintragen. Öffentliche Internetprofile sollten HTTPS verwenden.

## HTTP-Endpunkte

- `GET /.well-known/simpleoffice-federation`
- `GET /federation/v1/discovery/peers?country=DE`
- `POST /federation/v1/discovery/register`
- `GET /federation/v1/discovery/resolve?lookup=<sha256>`
- `POST /federation/v1/discovery/signal`
- `GET /federation/v1/discovery/signal?peer_id=<peer>`
- `GET /federation/v1/discovery/trust-claims`
- `POST /federation/v1/pairing/claim`
- `POST /federation/v1/pairing/status`

Eine Directory-Registrierung ist nur ein Discovery-Hinweis und keine
administrative Änderung einer Peer-Verbindung. Eine bisher unbekannte Peer-ID
wird deaktiviert, ohne Token und ohne Daten-Policy angelegt. Bei einer bereits
bekannten Peer-ID bleiben Zieladresse, Anzeigename, Token, Aktivierung und
Policy unverändert; eine Änderung dieser Werte erfordert weiterhin eine
bewusste administrative Konfiguration beziehungsweise den Pairing-Ablauf.

## Admin

`/admin/federation/peer-discovery`

Dort gibt es als ersten Schnellweg **„Netzwerk scannen“**. Außerdem können Peers nach Land, URL/IP oder E-Mail gesucht, QR-Codes ausgetauscht, persönliche Prüfungen bestätigt, Trust-Level gesetzt und die Weitergabe jeder Trust-Beziehung einzeln festgelegt werden.

Unter **Auf diesem Gerät empfangen** zeigt der LAN-Empfangshinweis seine
genaue Frist in UTC. Ein Neuladen zeigt, ob das Zeitfenster noch aktiv oder
abgelaufen ist. Auch danach kann die Instanz gefunden werden. Aktiviere
den Hinweis nur dann erneut, wenn das Suchprofil wieder Bereitschaft
anzeigen soll. Er öffnet keinen Port und ändert weder Pairing, Trust noch
Datenfreigaben. Bei Übertragungen, die nur in eine Richtung funktionieren,
prüfe unter **Federation → Peers** auf der sendenden Instanz die Verbindung
in Richtung der Empfängerinstanz. Ein abgelaufener Hinweis allein erklärt
keinen Fehler einer bereits eingerichteten Übertragung.

Unter **Federation → Peers → Bearbeiten** wird ein geeigneter aktiver Peer
separat als Rendezvous-Relay freigegeben. Für bestehende Installationen bleibt
der Schalter nach dem Update aus; es ist keine Datenmigration erforderlich.
Rollback bzw. Widerruf erfolgt durch Abschalten desselben Schalters. Peer-Token,
Trust und alle Daten-Policies bleiben dabei unverändert.

Für eine bereits per Discovery oder QR bekannte Identität mit öffentlichem Schlüssel kann ein Administrator einen peer-gebundenen Pairing-Code erzeugen. Der Code wird nur in der unmittelbaren, mit `Cache-Control: no-store` ausgelieferten Antwort angezeigt und kann dort widerrufen oder durch einen neuen Code ersetzt werden. Auf der Gegenstelle wählt ein Administrator denselben bekannten Peer, gleicht Fingerprint und Zieladresse bewusst ab und gibt den Code ein. Vor der Übertragung prüft SimpleOffice das öffentliche Profil erneut über eine DNS-Rebinding-geschützte, an die geprüfte IP gebundene Verbindung; Peer-ID, öffentlicher Schlüssel und Fingerprint müssen exakt der bekannten Identität entsprechen. Die Übersicht zeigt `wartet`, `beansprucht` oder `abgelaufen`, aber niemals den Code oder seinen Digest. Ein Remote-Statusabruf ermöglicht die Wiederaufnahme nach einem Neustart. Erzeugung, Beanspruchung, Statusabruf und Widerruf aktivieren keinen Peer und ändern weder Trust noch Datenrechte.

## LAN/VPN: Nur eine Richtung funktioniert

**A und B sind zwei eigene Instanzen.** Für A → B zählt die Sicht des
SimpleOffice-Prozesses auf A (bei Docker: aus dem Container), nicht die des
Browsers am Arbeitsplatz. Für B → A gilt das entsprechend.

1. **Ziel und Profil auf beiden Seiten prüfen.** Auf A unter
   **Federation · Netzwerk → IP / URL → Prüfen & Kompatibilität testen**
   die von A erreichbare Basis-URL von B eintragen; auf B dasselbe mit der
   URL von A. Bei einem Reverse Proxy gehört der Basispfad dazu, z. B.
   `https://office-b.example/simpleoffice`; den Well-Known-Pfad, Query,
   Fragment und Zugangsdaten nicht anhängen. Wird eine Instanz nur per Scan
   oder QR angezeigt, beweist das weder den Rückweg noch das Pairing.
   Peer-ID, öffentlichen Schlüssel und Fingerprint beider Instanzen über
   einen vertrauenswürdigen Weg abgleichen. Bei einem gespeicherten Peer die
   tatsächlich hinterlegte Zieladresse über **Verbindung einrichten** prüfen;
   Discovery ersetzt sie nicht.
2. **Pairing vom aufrufenden Peer aus prüfen.** Für A → B auf A in der
   Zeile für B **Remote-Status prüfen** wählen. Ein erfolgreicher Abruf
   ohne für A hinterlegten Code ist kein Verbindungsfehler. Zum Beanspruchen
   auf B einen Code **für A** erzeugen und auf A in der Zeile für B
   **Code sicher beanspruchen**. Für B → A die Rollen tauschen. Weder
   Abruf noch Beanspruchung setzen einen Peer-Token, aktivieren den Peer
   oder vergeben Trust und Datenrechte.
3. **Nur die fehlerhafte Strecke eingrenzen.** Absenderseite: Zieladresse
   und Port, DNS aus dem Serverprozess, Routing im LAN/VPN, Firewall und
   TLS-Zertifikat für den eingegebenen Namen prüfen. Empfängerseite: Der
   Reverse Proxy muss unter demselben Basispfad den Profilabruf
   (`GET /.well-known/simpleoffice-federation`) **und** die Pairing-Aufrufe
   (`POST /federation/v1/pairing/claim` und `…/status`) an die richtige App
   weiterleiten, nicht auf eine Anmeldeseite umleiten. Ein Browserzugriff auf
   die Startseite zeigt das nicht. Falls das Profil stimmt, aber der
   signierte Aufruf abgewiesen wird, die gespeicherte Identität des Absenders
   auf der Empfängerseite und die Systemzeit beider Instanzen prüfen.
   TLS-Prüfung und Netzwerkregeln nicht als Fehlerumgehung abschalten.
4. **Bei bereits eingerichteten, aktiven Peers:** Unter **Federation → Peers**
   die signierte Netzwerkprüfung auf A und separat auf B starten
   (**Ausgehend signiert prüfen**, in älteren Versionen **Gegenseitig prüfen**).
   Der Knopf startet nur die ausgehende Probe dieser Instanz. Die
   eingehende authentifizierte Anfrage belegt eine von der Gegenseite
   gestartete Probe. Sie ist kein automatisch gestarteter Rücktest.
   Frische Ergebnisse und die erste fehlgeschlagene Stufe (DNS, TCP, TLS, HTTP oder Auth) vergleichen.
   Wenn nur die signierte Probe hinter einem Reverse Proxy mit Pfad scheitert,
   den Pfad abgleichen, den der Sender signiert und den die App tatsächlich
   prüft. Alternativ kann ein eigener Hostname ohne Basispfad verwendet
   werden, ohne die Signaturprüfung zu ändern.
   Pairing/Direktsuche und die signierte Probe verwenden nicht dieselben
   Freigaben für private Adressen: Die Ausnahme für ausdrücklich eingegebene
   lokale IPv4-Literale gilt für Direktsuche und Pairing, nicht für die
   signierte Probe. Siehe [Gegenseitige Netzwerkdiagnose](FEDERATION_PROTOCOL.md#gegenseitige-netzwerkdiagnose).
   Wenn beide Strecken funktionieren, aber z. B. nur Kalender oder
   Dokumente in eine Richtung fehlen, die Sende- und Empfangsrechte für
   genau diese Funktion getrennt prüfen, nicht die Freigaben pauschal
   erweitern.

## Netzwerk-Scan im Detail

Der Scan ist ein lokaler Komfortmechanismus für LAN/WLAN, Container-Netze und ausdrücklich angegebene lokale/VPN-Netze:

1. Ohne Eingabe lokale private IPv4-Adresse bestimmen und das zugehörige `/24` bilden, z. B. `192.168.178.0/24`.
2. Bei Container-/VPN-Betrieb optional eine explizite Scan-Basis angeben, z. B. `192.168.178.0/24` oder `100.110.89.0/24`.
3. Nur den bzw. die konfigurierten SimpleOffice-Ports prüfen.
4. Nur den festen Federation-Well-Known-Pfad unter der jeweiligen Basis-URL abrufen.
5. Antwortprofil, Federation-Protokollbereich und Feature-Versionen validieren.
6. Ergebnis der Kompatibilitätsprüfung lokal speichern; der Peer bleibt deaktiviert, unverified und ohne Datenrechte.

Damit wird kein fremdes Internetnetz durchsucht und Link-Local/Cloud-Metadata-Ziele bleiben gesperrt.

## Resource Commander

Der zweigeteilte **Resource Commander** unter `/resource-commander` übernimmt das klassische Commander-Prinzip für lokale und föderierte Ressourcen:

- links und rechts kann jeweils ein Provider gewählt werden;
- vorhandene aktive Federation-Peers werden als eigene Provider angeboten;
- wenn mindestens ein Federation-Peer verfügbar ist, wird er beim Öffnen bevorzugt auf der rechten Seite ausgewählt;
- Verifikationsstatus und lokales Trust-Level werden direkt am Federation-Pane angezeigt;
- die Aktionsleiste berücksichtigt die effektiven Provider-Capabilities. Lesen, Schreiben, Ordneranlage und Löschen werden nicht nur optisch, sondern weiterhin serverseitig geprüft;
- providerübergreifendes „Verschieben“ bleibt absichtlich eine sichere Kopie. Die Quelle wird dabei nicht automatisch gelöscht;
- Federation-Rechte ergeben sich weiterhin aus der lokalen Dokument-Policy. Der angezeigte Trust-Status ersetzt keine Berechtigung;
- Remote-Zugriff auf die Commander-API verwendet weiterhin das separate, in der Admin-Oberfläche gepflegte Commander-Inbound-Token bzw. peer-spezifische Commander-Credentials und nicht den allgemeinen Federation-Transport-Token. Die Umgebungsvariablen `SIMPLEOFFICE_RESOURCE_COMMANDER_TOKEN`, `SIMPLEOFFICE_RESOURCE_COMMANDER_PEER_TOKENS` und der dynamische Präfix `SIMPLEOFFICE_RESOURCE_COMMANDER_TOKEN_<PEER>` sind entfernt.

Damit bleibt Discovery/Trust von konkreten Datei-Rechten getrennt, während der Bedienweg für lokale und föderierte Dateien einheitlich ist.

## Sicherheitsregeln

- Discovery vergibt keine Datenrechte.
- Neue Discovery-Peers sind deaktiviert.
- LAN-Discovery ist benutzerinitiiert. Automatisch werden nur lokale RFC1918-`/24` gescannt; ausdrücklich angegebene RFC1918/RFC6598-Netze sind auf vier Netze, mindestens `/22` und 1024 Hosts begrenzt.
- Direkte Discovery rekonstruiert eine kanonische Server-Basis-URL mit optionalem sicheren Reverse-Proxy-Basispfad und ruft ausschließlich den festen Well-Known-Pfad darunter ab.
- Discovery-Profile dürfen maximal 64 verschachtelte JSON-Container einschließlich des Wurzelobjekts enthalten. Parserfehler und Überschreitungen werden als ungültige Discovery-Antwort abgewiesen; keine Trust- oder Datenfreigabe. Schlüssel und Zeichenketten müssen als UTF-8 kodierbar sein; alleinstehende Unicode-Surrogate werden vor der Profilspeicherung abgewiesen, gültige Unicode-Zeichen bleiben erlaubt. Doppelte Objektschlüssel (auch gleichlautende Werte oder äquivalent escaped Schlüssel) sowie nicht endliche Zahlen einschließlich numerischem Überlauf werden abgewiesen; endliche Zahlen bleiben erlaubt.
- Lokale Betriebssystem- oder OpenSSL-Fehler beim Erstellen des TLS-Kontexts beenden die Discovery ohne HTTP-Fallback. Es wurde noch keine Verbindung zum Ziel versucht; die Ursache liegt nicht im gewählten Transport zum Peer. Die Zertifikatsprüfung bleibt unverändert.
- Sobald eine HTTP-Antwort empfangen wurde, führen Fehler beim Lesen des Profilbodys (einschließlich Timeout und unvollständiger Daten) zum Abbruch, nicht zu einem erneuten Versuch über unverschlüsseltes HTTP. Auch HTTP-Protokollfehler beim Parsen von Statuszeile oder Headern führen zum Abbruch. Zeitüberschreitungen beim Warten auf Statuszeile oder Header nach gesendetem HTTP-Request führen ebenfalls zum Abbruch, auch wenn noch keine Antwortbytes eingetroffen sind. Auch andere Betriebssystem- oder TLS-Lesefehler in dieser Antwortphase (z. B. Connection Reset) brechen ohne HTTP-Fallback ab; Zertifikatsfehler behalten ihre spezifische Diagnose. Ein Verbindungsabbruch ohne Antwort (`RemoteDisconnected`) bleibt ein Transportfehler; bei ausdrücklich gewähltem HTTPS gibt es weiterhin keinen HTTP-Fallback.
- Direkte Discovery verwirft mehrdeutige HTTP-Antwortlängen (auch identische Mehrfachwerte), ungültige Content-Length-Werte, nicht unterstützte Transfer-Encoding-Werte und die Kombination beider Header. Ein einzelner dezimaler Längenwert, Chunked und Antworten bis zum Verbindungsende bleiben unterstützt. Meldet der HTTP-Headerparser einen Syntaxfehler, wird die Antwort verworfen, statt möglicherweise übersehene Längenangaben als EOF-Framing zu interpretieren.
- Eine bereits im HTTP-Header erkennbare Antwortlänge über 1 MiB wird vor dem Lesen des Bodys abgewiesen. Die tatsächliche Lesemenge bleibt auch bei Chunked- oder Close-delimited-Antworten begrenzt.
- Der Profilabruf begrenzt DNS je Transportversuch mit dem vorhandenen Resolver (0,1–30 s, standardmäßig 8 s, höchstens 16 gleichzeitig laufende begrenzte DNS-Abfragen pro Prozess). Bei DNS-Zeitüberschreitung endet der aktuelle Abruf ohne Verbindung oder HTTP-Fallback: Ein DNS-Timeout beweist nicht, dass HTTPS unerreichbar ist. Auch andere Betriebssystemfehler bei der Namensauflösung werden als DNS-Fehler ohne HTTP-Fallback behandelt. Eine neue Anfrage kann nach erfolgreicher Namensauflösung wieder mit HTTPS beginnen. TCP-/TLS-Verbindungs-Timeouts vor dem HTTP-Request erlauben bei fehlendem Schema weiterhin den bisherigen Fallback. Ein bereits laufender OS-Resolver kann erst bei seiner Rückkehr einen Platz freigeben. Dies ist kein Gesamtzeitlimit für DNS, TCP/TLS, HTTP und einen optionalen zweiten Transportversuch. Kann der lokale DNS-Worker nicht erzeugt oder gestartet werden, wird sein Platz sofort freigegeben; ein solcher lokaler Fehler führt nicht zum HTTP-Fallback. Auch wenn alle DNS-Plätze belegt sind, endet der aktuelle Abruf ohne Transportwechsel mit einem Kapazitätsfehler (weiterhin ein TimeoutError); ein neuer Abruf kann nach Freigabe wieder mit HTTPS beginnen.
- Loopback, Link-Local, Multicast, unspezifizierte und reservierte Netzwerkziele sind standardmäßig gesperrt; Link-Local-Ziele wie Cloud-Metadata-Endpunkte bleiben auch beim WLAN-Scan gesperrt.
- Private RFC1918-/ULA-Ziele sind für manuelle direkte Discovery nur nach explizitem serverseitigem Opt-in zugelassen.
- `DIRECT_ONLY` wird nie als Trust-Claim exportiert.
- E-Mail-Lookups übertragen keine Klartext-E-Mail.
- Rendezvous-Nachrichten sind kurzlebig, auf 16 KiB begrenzt und werden nur
  einmal ausgeliefert. Der Relay-Knoten nimmt nur aktiv konfigurierte Empfänger
  an und begrenzt die wartende Queue auf 100 Nachrichten pro Absender. Die
  aufrufende Instanz sendet und empfängt über einen Peer nur nach separatem,
  lokalem `rendezvous_relay.enabled`-Opt-in; ein aktiver Peer allein genügt nie.
- Trust-Hinweise anderer Peers führen niemals automatisch zu lokalem Trust.
- Pairing-Claim und -Status akzeptieren nur frische, einmalige und Ed25519-signierte Requests einer bereits bekannten, nicht gesperrten Peer-Identität. Ein erfolgreicher Claim vergibt weder Trust noch Aktivierung oder Datenrechte.
- Pairing-Codes werden im Admin-UI nur für bekannte Identitäten mit öffentlichem Schlüssel/Fingerprint erzeugt, ausschließlich einmal im `no-store`-Antwortdokument offengelegt und weder in Flash-Nachrichten noch Auditdetails übernommen.
- Der claimant-seitige Admin-Ablauf übermittelt den Code nur im JSON-Body an den erneut identitätsgeprüften, IP-gepinnten Peer. Code und Digest werden weder lokal persistiert noch in Auditdetails oder Statusmeldungen übernommen.
- Fingerprints müssen bei persönlicher Prüfung außerhalb des automatischen Discovery-Pfads verglichen werden.
