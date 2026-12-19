# Infrastruktur auf SSH-Hosts: Umsetzungsplan

Stand: Entwurf. Nachverfolgung [#1740](https://github.com/JensKapitza/SimpleOffice4Me/issues/1740).
Dieser Entwurf aktiviert keine Verbindung, installiert nichts und benötigt keine Anmeldedaten.

## Zielbild

Unter **Verwaltung → Infrastruktur** wählt der Betreiber einen eingerichteten Host und sieht Container, VMs und Speicherpools. Die gleiche Ansicht läuft in der Desktop-App und der Server-UI. Die Plattform, die SSH tatsächlich ausführt, wird in der Einrichtung angezeigt.

```text
Infrastruktur       Host: [Linux-Testhost]      [Status abrufen]
  Container        web-demo         läuft
  Virtuelle VM     Test-VM          aus
  VM-Speicher      vm-pool          52 / 200 GiB  · zuletzt geprüft: 08:00

  Spätere Aktionen: [Starten] [Herunterfahren] · [VM-Konsole]
  USB und Gast-IP: nur wenn der gewählte Anbieter und die Freigabe es erlauben.
```

Der Ablauf: UI → SimpleOffice-Backend (Rechte pro Host und Aktion) → typisierter Anbieteradapter → verifizierter SSH-Host → begrenzte Inventar- oder Aktionsschnittstelle. Die UI erhält nur die für diese Ansicht erforderlichen Felder, keine Engine-Rohdaten. [Remote-Anwendungen](REMOTE_ANWENDUNGEN.md) bleiben separat: Eine VM-Konsole ist weder ein Web-Terminal noch die Übernahme eines angemeldeten fremden Desktops.

## Profile, Berechtigungen und Transport

- Ein Betreiber legt Label, Anbieter, Ziel, Port und dedizierten SSH-Benutzer fest und bestätigt den Hostschlüssel über einen vertrauenswürdigen Weg. Unbekannter oder geänderter Schlüssel blockiert vor der Anmeldung; kein automatisches Akzeptieren. Keine Schlüssel im Browser, in GitHub, in einer Demo oder in Logs. Keine Weitergabe des SSH-Agents an den Zielhost.
- Ein Profil bindet die genaue Ausführungsinstanz, den Host und beim Proxmox-Verbund den Knoten. Loopback ist erlaubt, aber nicht privilegiert: Aus einem SimpleOffice-Container bedeutet localhost zunächst dieser Container, nicht sein Linux-Host. Kein automatischer Wechsel auf Hostnetz, Root, freigegebenen Engine-Socket oder unsicherere Verbindung.
- Inventarrolle und Aktionsrolle sind getrennt. Nur feste Abfragen und Aktionen mit vom Provider gelesenen und revalidierten Objekt-IDs, keine Ausführung einer vom Browser gelieferten Zeichenfolge. Der SSH-Zugang selbst ist kein Leseschutz: der Schlüsselnutzer oder Host-Connector muss seine Schnittstelle ebenfalls auf die gewährten Operationen begrenzen. Keine Anmeldung an einem automatisch entdeckten Rechner.
- Keine Host- oder Ressourcendetails in allgemeinen Telemetrie-/Anwendungslogs. Aktion, Akteur, Ziel-ID und überprüftes Ergebnis lokal protokollieren; begrenzte Antwortgröße und Zeit pro Abfrage. Bei einer Netzwerkunterbrechung nach einer Änderung Zustand erneut lesen, nicht blind ausführen.

## Anbieter und gemeinsame Zustände

| Anbieter | Erste lesende Stufe | Spätere Aktionen |
| --- | --- | --- |
| Rootless Podman | Containername, stabile ID und Zustand; Speichernutzung nur bei verfügbarer Quelle | Bewusst starten/stoppen; keine Host-Mounts oder privilegierten Container anlegen |
| Docker | Dieselbe Ansicht über einen eigenen eingeschränkten Adapter; kein Docker-Socket im Webprozess | Je Host und Container explizit freigegebene Aktionen |
| KVM/libvirt | Domänen und Storage-Pools über libvirt mit SSH; lesende Verbindung zuerst | Boot/Shutdown vorhandener VMs, feste Vorlagen als eigene Fähigkeit |
| Proxmox | Authentifizierte offizielle API mit kleinstmöglicher Leseberechtigung; bei SSH-Vorgabe zweckgebundener Transport zum festen API-Ziel und weiterhin TLS-Prüfung | Objektbezogene Rechte und Aufgabenstatus; keine SSH-Root-Shell als Ausgangspunkt |

Ein Inventardatensatz trägt intern Profil-ID, Anbieter, providerseitige Objekt-ID und ggf. Knoten-ID. Gleiche Namen auf zwei Hosts sind nicht identisch. Verbindungszustand ist getrennt von Ressourcenzustand: eine nicht erreichbare VM wird nicht als »aus« angezeigt. Ein veralteter Messwert bleibt als solcher sichtbar. Speicher in Byte übertragen, Anzeige in GiB. VM-Datenträgergröße, belegter Poolspeicher und Gast-Dateisystembelegung nicht vermischen. Fehlend/unbekannt bleibt leer statt null Byte.

## Arbeitspakete und Abnahme

1. **[#1741](https://github.com/JensKapitza/SimpleOffice4Me/issues/1741)**: Profil und lesende Containeransicht. Zwei getrennte Testhosts mit gleichen Namen, Rechteverlust, Verbindungsfehler, geänderter Hostschlüssel, kein Leck in Protokollen. Optionaler Speicherwert darf nie als gemessene Null dargestellt werden.
2. **[#1742](https://github.com/JensKapitza/SimpleOffice4Me/issues/1742)**: VM-/Pool-Inventar. Libvirt-Testtreiber für Verträge und getrennte isolierte KVM-/Proxmox-Systeme für echte Abnahme; LXC ist nicht automatisch als KVM-VM abgedeckt.
3. **[#1743](https://github.com/JensKapitza/SimpleOffice4Me/issues/1743)**: Start und reguläres Herunterfahren/Stoppen. Objektzustand vor und nachher lesen. Anlegen erst mit zugelassener Vorlage oder vorregistriertem Image und benanntem Zielpool. Keine freie Import-URL, kein Löschen, kein automatisches Hard-Off.
4. **[#1744](https://github.com/JensKapitza/SimpleOffice4Me/issues/1744)**: VM-Konsole, USB und Gastnetz als getrennte Freigaben. Konsole kurzlebig und an Nutzer, Host und VM gebunden, nicht öffentlich erreichbar; Fernbedienung separat. USB ist ein Gerät am Zielhost: Verfügbarkeit, Konflikt und Abziehen prüfen. IP nur für den Gast per unterstützter DHCP-Reservierung oder Gastkonfiguration wie Cloud-Init, mit altem Wert und Rückweg. Niemals das Hostnetz implizit umstellen.

Desktop, Server nativ und SimpleOffice im Container getrennt testen: Loopback und abgelegenen SSH-Host, ohne echte Nutzerdaten. Anzeige weiterhin bedienbar bei 390 px und per Tastatur. Netzwerk-/Hostgrenze, widerrufene Rechte, unbekanntes Ergebnis, Hardwaretests und verfügbares Release getrennt ausweisen.

## Herstellerdokumentation

- [Podman Remote](https://docs.podman.io/en/latest/markdown/podman-remote.1.html)
- [Docker Engine: Zugang zum Daemon schützen](https://docs.docker.com/engine/security/protect-access/)
- [libvirt-Verbindungsadressen und SSH-Transport](https://libvirt.org/uri.html)
- [Proxmox: Rechte und API-Tokens](https://pve.proxmox.com/pve-docs/pveum.1.html)
- [Proxmox: VM-Verwaltung und Konfigurationsoptionen](https://pve.proxmox.com/pve-docs/qm.1.html)
