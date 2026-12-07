# SPDX-License-Identifier: Apache-2.0
#
# Unix port variant for the S02 storage fixtures: the pinned tree's VFS,
# littlefs and FAT drivers, nothing frozen, and no feature that needs a
# submodule or a system library. Threads stand in for core 1 in bench.py.
FROZEN_MANIFEST =
MICROPY_PY_FFI = 0
MICROPY_PY_BTREE = 0
MICROPY_PY_SSL = 0
MICROPY_PY_THREAD = 1
MICROPY_USE_READLINE = 0
MICROPY_VFS_FAT = 1
MICROPY_VFS_LFS2 = 1
