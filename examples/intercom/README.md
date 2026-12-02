# Eigenständige Türsprechanlage: Entwicklungsprüfstand

Dieser Ordner ist ein unabhängiger Python-Prüfstand. Er braucht weder eine
SimpleOffice4Me-Instanz noch eine Internetverbindung. Es gibt noch keinen
Hardware-Installer, WLAN-Mesh-Dienst oder Gegensprechkanal. Ein optionaler
ALSA-Adapter ist auf einen ausdrücklich gewählten lokalen Ausgang begrenzt.

```sh
cd examples/intercom
python3 -m unittest discover -v
```

Die Linux-CI führt dieselbe Suite im verpflichtenden PR-Regressionstest und
in den Python-Tests auf Main aus.

Die Tests erzeugen temporäre Zertifikate mit OpenSSL und binden ausschließlich
synthetische lokale Testverbindungen. Sie prüfen Tasterfreigabe, Etagenbindung,
Geräteschlüssel, Socket-Weiterleitung und Quittierung, lokale Klingeltöne als
WAV-Adapter und eine bestätigte Offline-Übernahme eines Kameraplans. Ein
Rückwegabbruch und eine erneute Zustellung werden getrennt geprüft. Die
Audiowiedergabe auf Hardware und die Wirkung eines Stromausfalls zwischen
Buchung und Tonausgabe sind nicht durch diese Tests abgesichert.

[Kopplung und Ersatzgerät](PEER_COMMISSIONING.md) ·
[Abgrenzung von Klingel, Ton und Kamera](STANDALONE.md)

**Grenzen:** Der Prüfstand ist kein öffentlicher Server. Die Test-HTTP-Adapter,
der synthetische Trust Store und der Testschlüssel-Aussteller eignen sich nicht
als Produktionsdienste. Der optionale ONVIF-Netzzugriff ist hier noch nicht
implementiert. Der Klingelpfad verlangt keine App-Konfiguration zur Laufzeit.
