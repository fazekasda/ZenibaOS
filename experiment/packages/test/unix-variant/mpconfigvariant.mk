# SPDX-License-Identifier: Apache-2.0
#
# Unix port variant for the S04 package fixtures: the pinned tree's VFS,
# littlefs and FAT drivers and the loader test module (USER_C_MODULES =
# firmware/runtime/tests/unix), nothing frozen, and no feature that needs a
# submodule or a system library.
FROZEN_MANIFEST =
MICROPY_PY_FFI = 0
MICROPY_PY_BTREE = 0
MICROPY_PY_SSL = 0
MICROPY_PY_THREAD = 0
MICROPY_USE_READLINE = 0
MICROPY_VFS_FAT = 1
MICROPY_VFS_LFS2 = 1
