# SPDX-License-Identifier: Apache-2.0
#
# Unix port variant for the U01 shell fixtures. USER_C_MODULES holds the
# loader's _zltest, the S05 _zeniba_disk (simulated hooks) and _zsv; see
# experiment/launcher/default.nix. Nothing frozen, no feature that needs a
# submodule or a system library. _thread is a fixture stand-in: the
# dispatcher fake runs both slots on one thread.
FROZEN_MANIFEST =
MICROPY_PY_FFI = 0
MICROPY_PY_BTREE = 0
MICROPY_PY_SSL = 0
MICROPY_PY_THREAD = 0
MICROPY_USE_READLINE = 0
MICROPY_VFS_FAT = 1
MICROPY_VFS_LFS2 = 1
