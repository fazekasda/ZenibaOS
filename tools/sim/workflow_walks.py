# SPDX-License-Identifier: Apache-2.0
# The button presses of the emulator's workflow check (task E13b). smoke.nix
# puts this file in front of workflow_screens.py, which draws the screen after
# each press on the unix port, and workflow.py imports it to press the same
# buttons on the badge and wait for that screen. The screen after press n of a
# walk is NAME-n. A button with a leading "~" is pressed without comparing the
# screen after it: the screen there has a text that the unix port cannot know.

# Each walk starts at the launcher, or at what the boot showed (HELD, BROKEN).
# The launcher holds the packages in folder order, then Processes, Settings,
# Files, ..., USB disk mode, Storage and recovery, and UP and DOWN wrap.
WALKS = {
    # H4.02, on a settings volume that does not mount. Recovery, "Format
    # settings volume", two of the three presses of B and then C, and once
    # more with UP. Nothing may be written.
    "keep": "up a down down a b b c down down a b b up",
    # H4.02: the same row and all three presses.
    "format": "up a down down a b b b",
    # H5.02: Settings, Boot apps, foreground clock (A: next), worker minutely
    # (B: previous, from "none" round to the end), Save.
    "boot": "down down down a ~up up a a down b down a",
    # H5.05 HOME, H5.06 Processes, worker slot, B, then H5.07 Files, apps,
    # minutely, B, A.
    "wear": "home down down a down b home down down a a down down b a",
    # H5.07 with the worker still running: HOME, Files, apps, minutely.
    "busy": "home down down down down a a down down b a",
    # H5.10: what the launcher still lists beside the broken clock.
    "broken": "up up",
}

# The clock of H5.13: set before the reset, so the screen after it shows a
# known time. CLOCK_FRAMES pictures, one a second, cover the boot and the
# measurement.
CLOCK_SET = "2026-12-25 12:00:00"
CLOCK_FRAMES = 40
