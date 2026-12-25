# SPDX-License-Identifier: Apache-2.0
# The button presses of the emulator's host tests (task E13a). usbipcheck.nix
# puts this file in front of host_screens.py, which draws the screen after each
# press, and in front of hostcheck.py, which presses the buttons on the badge
# and waits for that screen. The screen after press n of a walk is NAME-n. Both
# walks start at the clock, which the saved selection starts at boot.

# With the first broken wifi.json already on the drive: the launcher with the
# folder Café, another copied app, the Wi-Fi page of Settings and Files. One
# disk mode visit and one boot serve both H8.4 and the first H8.6 file.
NAMES_WALK = "home a down down a home down down a a down home down a a down a"
# For each later broken file: the launcher, Settings, the Wi-Fi page and its
# "Saved file" row, then Files.
WIFI_WALK = "home down down down down a a down home down a"

# What Linux writes to wifi.json: a name for the screens, the content and the
# reason that the badge gives. The key must never be printed.
WIFI_KEY = "synthetic-key-9"
BROKEN_WIFI = (
    ("cut", '{"v": 1, "networks": [', "not JSON"),
    ("field", '{"v": 1, "selected": "lab-net", "networks": [{"ssid": "lab-net", "password": "%s"}]}' % WIFI_KEY,
     "network 1: unknown field (allowed: ssid, key)"),
)
