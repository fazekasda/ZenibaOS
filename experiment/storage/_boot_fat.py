# SPDX-License-Identifier: Apache-2.0
#
# Replaces the vendor _boot_fat.py in the ZenibaOS S02 image. The vendor
# file formatted "/" whenever it failed to mount; zeniba_storage formats only
# an erased private partition and leaves anything else untouched (see that
# module). The public FAT is mounted read-only at /system as before. Neither
# step raises: a failure leaves that volume unmounted and the boot goes on.
import vfs
import machine  # noqa: F401

import zeniba_storage

zeniba_storage.mount_boot()

try:
    import rp2
    from _zeniba_flash import PRIVATE_BYTES

    USER_FLASH_SIZE = rp2.Flash().ioctl(4, 0) * rp2.Flash().ioctl(5, 0)
    bdev = rp2.Flash(start=0, len=USER_FLASH_SIZE - PRIVATE_BYTES)
    vfs.mount(vfs.VfsFat(bdev), "/system", readonly=True)
    del rp2, bdev, USER_FLASH_SIZE, PRIVATE_BYTES
except:  # noqa: E722
    pass

del vfs
