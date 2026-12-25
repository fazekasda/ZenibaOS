# SPDX-License-Identifier: Apache-2.0
#
# The app of the emulator's disk mode test (task E12). usbipcheck.nix adds
# assets/data0.bin to data3.bin to the folder; the flash image does not hold
# it. The screen shows a sum of those files, so only a copy that arrived whole
# draws the expected picture.
import _zeniba as z
import _zeniba_board as b
import sums


def start(ctx):
    total = sums.of(z)
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0x0064)
    b.fill(8, 8, 144, 24, 0x07E0)
    b.text(16, 48, "DISK TEST", 2, 0xF7BF)
    b.text(16, 80, "%08x" % total, 2, 0xFE8B)
    b.present()
