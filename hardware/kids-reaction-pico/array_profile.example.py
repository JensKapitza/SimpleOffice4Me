"""Example RP2 profile. Copy as array_profile.py only after checking your board."""

# Five normally-open momentary switches to GND; numbers are GPIOs, not pin numbers.
BUTTONS = (15, 10, 11, 12, 13)
# Optional active-low DIP grants game selection. Open/removed means no game.
DIP = 2
# Use only if the target MicroPython build exposes an independent named LED.
FIND_LED = "LED"
# Reserve any display bus pins here before choosing button/LED inputs.
RESERVED = ()
# Leave disabled until an optional display adapter is installed.
DISPLAY_KEY = None
HOLD_MS = 2000
