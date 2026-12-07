# SPDX-License-Identifier: Apache-2.0
#
# Replaces the vendor _boot_fat.py in the ZenibaOS S02 image. The vendor
# file formatted "/" whenever it failed to mount; zeniba_storage formats only
# an erased private partition and leaves anything else untouched (see that
# module). The public FAT is mounted read-only at /system as before, and a
# failed FAT mount still changes nothing.
import rp2
import vfs
import machine  # noqa: F401

import zeniba_storage
from _zeniba_flash import PRIVATE_BYTES

zeniba_storage.mount_boot()

USER_FLASH_SIZE = rp2.Flash().ioctl(4, 0) * rp2.Flash().ioctl(5, 0)
bdev = rp2.Flash(start=0, len=USER_FLASH_SIZE - PRIVATE_BYTES)
try:
    fat = vfs.VfsFat(bdev)
    vfs.mount(fat, "/system", readonly=True)
except:  # noqa: E722
    pass

del rp2, vfs, bdev, USER_FLASH_SIZE, PRIVATE_BYTES
