"""Inert template. Copy privately as network_profile.py and provision explicitly."""

# GPIO numbers, not pin numbers. Key 1 long only arms this standalone profile.
BUTTONS = (15, 10, 11, 12, 13)
HOLD_MS = 2000
STATUS_LED = "LED"
WIFI_SSID = ""
WIFI_PASSWORD = ""
# Supply a locally provisioned UTC day and set the board RTC separately.
MIN_UTC_DAY = (0, 0, 0)
# Build local Target(ip, certificate_hostname, port, path, method, ca_der, token)
# instances, then map explicitly selected momentary keys 1–7 to them here.
BINDINGS = {}
