# SPDX-License-Identifier: Apache-2.0
#
# Replaces the vendor boot.py in the ZenibaOS P08 lifecycle image. The vendor
# one imports badgeware, which constructs st7789.ST7789(). That module is not
# in this image: the P02 board services own the panel through _zeniba_board.
# Keep the vendor's C++ allocation mode.
import cppmem

cppmem.set_mode(cppmem.MICROPYTHON)
