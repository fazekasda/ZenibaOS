# SPDX-License-Identifier: Apache-2.0
#
# Replaces the vendor _msc.py in the ZenibaOS S05 image. The vendor module
# wrote a FAT backup to "/" and then called rp2.enable_msc() on top of the
# running badge, exporting the public volume while the firmware still had it
# mounted. Here disk mode is a boot of its own: importing this module asks
# for it exactly as the launcher does, and the badge restarts into it.
import zeniba_disk

zeniba_disk.request()
