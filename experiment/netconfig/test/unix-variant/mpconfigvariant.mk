# SPDX-License-Identifier: Apache-2.0
#
# Unix port variant for the S06 fixtures: the S03 storage variant's VFS,
# littlefs and FAT drivers, plus sockets and TLS through the pinned
# lib/mbedtls (reference.buildRoot carries it). Nothing frozen, no libffi,
# no readline.
FROZEN_MANIFEST =
MICROPY_PY_FFI = 0
MICROPY_PY_BTREE = 0
MICROPY_PY_SSL = 1
MICROPY_SSL_AXTLS = 0
MICROPY_SSL_MBEDTLS = 1
MICROPY_PY_SOCKET = 1
MICROPY_PY_THREAD = 1
MICROPY_USE_READLINE = 0
MICROPY_VFS_FAT = 1
MICROPY_VFS_LFS2 = 1
