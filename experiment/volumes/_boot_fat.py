# SPDX-License-Identifier: Apache-2.0
#
# Replaces the S02 _boot_fat.py in the ZenibaOS S03 image. The private
# littlefs is mounted at / by zeniba_storage exactly as in S02: formatted
# only when erased, anything else left untouched. The public FAT is then
# mounted read-write at /system by zeniba_volumes, which retries I/O errors
# and never formats. Neither step raises: a volume that fails stays
# unmounted, main.py sends the wearer to recovery, and the boot goes on.
import vfs
import machine  # noqa: F401

import zeniba_storage

zeniba_storage.mount_boot()

try:
    import zeniba_volumes

    zeniba_volumes.mount_boot()
except Exception as e:  # noqa: BLE001
    try:
        print("ZenibaOS: public volume boot mount failed: %r" % (e,))
    except Exception:  # noqa: BLE001
        pass

del vfs
