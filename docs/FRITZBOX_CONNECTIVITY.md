# FRITZ!Box connection across routed networks

SimpleOffice opens TR-064 connections from the application server. The browser
does not contact the router. The saved URL must resolve and be reachable from
the server process (or its container).

## Recommended setup

1. Keep the FRITZ!Box reachable through a private network route. If the server
   and router are separated by several NAT routers, use a routed VPN such as a
   site-to-site WireGuard connection and enter the FRITZ!Box's private address
   as seen from the server. `fritz.box` can resolve to a different, nearer
   router in cascaded networks; use the intended router's address explicitly.
2. In the FRITZ!Box, enable **Zugriff für Anwendungen im Heimnetz**. The account
   used for phone-book sync also needs the **Telefonie** permission.
3. Use `http://fritz.box:49000` only on a trusted private route. HTTPS endpoints
   require a certificate trusted by the server and matching the configured
   hostname.

## HTTPS port translation

An explicitly configured HTTPS port is supported, including nonstandard ports
used by port translation. Ports must be between 1 and 65535; URLs must not
contain user information, even empty user information. Requests are checked
against the configured scheme, hostname and effective port before DNS resolution.
If a translation is used, every NAT layer must have
a route/forward to the next layer and the certificate must be valid for the
hostname entered in SimpleOffice. Plain HTTP remains restricted to private
addresses and the standard local TR-064 ports.

Directly publishing TR-064 to the public Internet is not recommended. Prefer a
VPN route; carrier-grade NAT cannot be solved with port forwarding alone. This
integration does not discover routers across routed boundaries or perform NAT
traversal. All router HTTPS requests retain certificate verification, pin the
resolved destination IP for the request, and reject redirects.

## Changing the connection target

A changed scheme, host, effective port or username requires a freshly entered
password. If contact UID mappings exist, confirm the target change explicitly;
the local mappings and selected phonebook are reset, without deleting router
contacts. A different address for the same physical router can therefore
create duplicate contacts; review the target phonebook before sending.
An unchanged authority (including an explicit default HTTPS port) retains
its mappings and saved password. Stale sync forms and mapping writes from
an earlier connection cannot be applied to a replacement connection. An
already submitted request to the old router may still complete; finish ongoing
syncs before changing the target. An invalid legacy address can be repaired
under the same new-password and mapping-confirmation rules.

If a stored password cannot be decrypted (for example after restoring a
configuration with a different installation key), discovery and synchronization
stop before connecting and ask for the password again. The encrypted value is
not automatically erased, and a fresh password for the same target preserves
its existing contact mappings. Choose the save-password option to store the
replacement using the current key. No decryption details or secrets are shown.

## Verbindungswechsel / Replacing a connection

Beim Wechsel bleiben die bisherige Verbindung und ihre Kontaktzuordnungen erhalten, bis der lesende Telefonbuchtest für das neue Ziel mit den eingegebenen Zugangsdaten erfolgreich ist. Ändert sich die bisherige Verbindung während des Tests, lade die Ansicht neu.

The previous connection and its contact mappings are retained until the new target passes the read-only phonebook check with the supplied credentials. If the previous connection changes during this check, reload the page.

## Beschädigte Konfiguration / Unreadable configuration

Eine fehlende Konfigurationsdatei erlaubt die Ersteinrichtung. Eine vorhandene, nicht lesbare oder strukturell ungültige Datei (auch mit doppelten JSON-Schlüsseln oder ungültigen Zahlenwerten) sperrt dagegen Einrichtung und Synchronisierung, damit bestehende Zuordnungen nicht überschrieben werden. Die Kontaktansicht meldet einen vorübergehenden Fehler (HTTP 503). Sichere die vorhandene Datei vor einer manuellen Wiederherstellung aus einer geprüften Sicherung; keine automatische Neuinitialisierung.

A missing configuration file permits first-time setup. An unreadable or structurally invalid existing file (including duplicate JSON keys or invalid number constants) blocks setup and sync instead of overwriting existing mappings. The contact view returns HTTP 503. Preserve the existing file before manually restoring a verified backup; no automatic reinitialization.

Ungültige gespeicherte Kontakt-UIDs (z. B. negative Werte, Wahrheitswerte oder nichtnumerische Strings) blockieren ebenfalls den Zugriff, statt als fehlende Zuordnung einen neuen Routerkontakt anzulegen. Ältere ASCII-Ziffernstrings bleiben lesbar.

Invalid stored contact UIDs (for example negative values, booleans or nonnumeric strings) also block access instead of treating the mapping as missing and creating a new router contact. Legacy ASCII digit strings remain readable.
