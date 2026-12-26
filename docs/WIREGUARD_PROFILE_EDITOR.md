# WireGuard profile editor

The first implementation stage provides an administrator-only, local profile review and export page under **Mini Services → WireGuard-Profile**. It accepts a UTF-8 WireGuard `.conf` file up to 64 KiB, shows the supported editable fields, and downloads a new `wireguard-profile.conf` after explicit submission. It does not install a client, change network state, or activate a tunnel.

## Secret handling

PrivateKey and PresharedKey values are validated as 32-byte WireGuard keys, retained in a short-lived server-side draft, and not placed in rendered HTML, URLs, audit details, or application logs. Draft files are owner-scoped, created with mode `0600` in a `0700` directory, and expire after 15 minutes. A successful export deletes the draft. A process restart can leave an expired file until the next draft operation; the next operation removes expired and excess drafts.

Unknown setting names are shown without their values and are retained byte-for-text in the exported profile. Command hooks (PreUp, PostUp, PreDown, PostDown) are never executed. Their presence blocks export so an edited file cannot silently preserve an executable hook. The source must be reviewed and cleaned outside this page before export.

## Editable fields

The editor currently supports Interface Address, DNS, MTU and Table, plus Peer PublicKey, AllowedIPs, Endpoint and PersistentKeepalive. Empty values remove the matching setting. Peer order and comments are preserved. `Table = off` is shown explicitly because it disables automatic wg-quick routes; AllowedIPs are displayed as profile data and are not represented as proof of a route, default route, kill switch, or equivalent behavior in NetworkManager or Windows.

## Current limits

The page does not manage profiles already installed by Linux `wg-quick`, NetworkManager, or the official Windows client. It does not activate, deactivate, install, or update those clients. It does not implement WireGuard cryptography or networking. Later work can add read-only client detection and explicit per-platform import/activation after separate platform tests. Android, macOS, and container host integration are not claimed.

## Verification

`tests.test_wireguard_profile` exercises parser validation, secret redaction, unknown-field preservation, hook blocking, draft ownership/permissions/expiry, CSRF, administrator authorization and export. The named Playwright test uploads and exports a synthetic profile at 390 px and 1280 px, checks that private material is absent from page text, and verifies edited values in the downloaded file. Tests use synthetic keys and configuration only.

### Compatibility is not activation

The editor can preserve settings that the separate Linux container runtime (#1823) deliberately does not support. A profile that is valid for export is not proof of compatibility with that runtime. It accepts a single IPv4 split-tunnel peer and explicit permitted TCP service ports; DNS, MTU, Table, IPv6, several peers, default routes and unknown directives are outside that initial runtime's profile contract. Command hooks are blocked from export and never executed. The endpoint must remain reachable outside the configured tunnel routes. No fields are silently stripped to make an export appear runnable. Client installation, actual connectivity/handshake and LAN DHCP or relay remain separately authorized and tested. The editor never activates a tunnel.
