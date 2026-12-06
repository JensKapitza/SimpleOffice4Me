# Debian-13-Testabbild für ältere Raspberry Pi Zero

Dieses Abbild ist für den ursprünglichen Zero, Zero W und Zero WH
(ARMv6, Debian `armel`). Der **Zero 2 W** braucht das separate ARM64-Abbild.

- Inhalt: Debian, SimpleOffice Mini-Station, Cockpit, WLAN-Werkzeuge
  und USB-WLAN-Firmware sowie Kamera- und Audio-Werkzeuge. Die Paketprüfung
  verlangt den USB-Audiotreiber `snd-usb-audio`; das prüft noch keinen
  angeschlossenen Adapter. Für
  GPIO-Taster liegen `gpioinfo` und die libgpiod-v2-Bindings für
  `/usr/bin/python3` bei. Das Abbild startet keinen Klingeldienst.
- Im Emulator geprüft: Debian startet aus der SD-Datei; Stations-
  und Netzwerkdienste starten. Nicht geprüft: Pi-Startfirmware auf
  echter Hardware, konkreter WLAN-Stick, Funk, echte Kamera und Ton.
- Beide lokalen Startprüfungen bleiben zeitlich begrenzt (45 Sekunden pro
  Dienst). Die Netzwerkaufnahme wartet bei gemeinsamem Start auf den
  Stationscheck und `network.target`, nicht auf eine Internetverbindung.
  Die ARMv6-CI verlangt die erfolgreiche Beendigung beider Dienste und
  lehnt auch einen vorherigen Timeout im Bootprotokoll ab.
- Der reine Build-Container läuft nach der Paketinstallation standardmäßig
  unprivilegiert. Vor dem Export prüft CI ohne Netzwerk, Schreibzugriff
  oder Linux-Capabilities die lesbaren Boot- und Mountdateien, die
  Python-Laufzeit (reguläre, nichtleere ausführbare Datei; gültige Symlinks
  erlaubt) und eine leere Maschinenidentität. Das Prüfskript wird
  nicht in das SD-Abbild übernommen; die separate QEMU-Bootprüfung bleibt
  unverändert.
- Kein vorkonfiguriertes WLAN, kein Standardpasswort und kein freier
  Fernzugriff. SSH und Cockpit bleiben gesperrt. Das ist zunächst ein
  Starttest, keine vorkonfigurierte oder produktive Klingel.

1. ZIP entpacken und im entpackten Ordner `sha256sum -c SHA256SUMS`
   ausführen.
2. Die Datei `simpleoffice-ministation-trixie-armel-zero-test.img.xz`
   auf eine **leere Test-SD-Karte** schreiben. Das Schreiben löscht
   die Zielkarte vollständig. Keine produktive Karte überschreiben.
3. Den ersten Test mit Bildschirm am Pi durchführen. Geräte ohne
   eingebautes WLAN benötigen zusätzlich einen unterstützten
   USB-WLAN-Stick. Eine USB-Kamera und ein WLAN-Stick gemeinsam
   benötigen am Zero einen USB-OTG-Hub, bei Bedarf mit eigener
   Stromversorgung.
