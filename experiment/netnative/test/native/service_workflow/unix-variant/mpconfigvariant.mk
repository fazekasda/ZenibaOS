# SPDX-License-Identifier: Apache-2.0
#
# N45: the shell's FAT and littlefs drivers plus the production service
# host. No socket, TLS or thread module: the production service gets its
# lwIP, Mbed TLS and clock from the test usermod and the pinned libraries.
# AddressSanitizer and UndefinedBehaviorSanitizer as in the native variants.
FROZEN_MANIFEST =
MICROPY_PY_FFI = 0
MICROPY_PY_BTREE = 0
MICROPY_PY_SSL = 0
MICROPY_PY_SOCKET = 0
MICROPY_PY_THREAD = 0
MICROPY_USE_READLINE = 0
MICROPY_VFS_FAT = 1
MICROPY_VFS_LFS2 = 1

CFLAGS_EXTRA += -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-sanitize=nonnull-attribute \
	--param asan-use-after-return=0 -fno-omit-frame-pointer -DMP_ASAN=1 -DMP_UBSAN=1
LDFLAGS_EXTRA += -fsanitize=address,undefined --param asan-use-after-return=0
