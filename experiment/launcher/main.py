# SPDX-License-Identifier: Apache-2.0
#
# Replaces the S05 main.py in the ZenibaOS U01 image. The rp2 port runs the
# frozen copy even if a volume holds a main.py, and _boot_fat.py has already
# loaded the storage modules from the firmware.
#
# The firmware shell (zeniba_shell, frozen) takes over from the P08 gate:
#
#   * a disk-mode boot (S05) draws the USB disk screen and exports the
#     public volume; nothing else starts;
#   * C held at start, or an unusable public volume (S03), opens the
#     on-screen recovery without starting saved apps;
#   * otherwise the saved worker starts first, then the saved foreground,
#     and the Wi-Fi join (S06) begins after the foreground is running.
#
# A missing or failing app returns to the built-in launcher with the
# reason. docs/launcher.md describes the boot, the screens and the
# interfaces later tasks build on. Ctrl-C at the console leaves the shell;
# zeniba_recovery.menu() is the console recovery.
import zeniba_shell

zeniba_shell.main()
