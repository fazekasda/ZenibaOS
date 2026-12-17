# SPDX-License-Identifier: Apache-2.0
#
# N18: the FAT driver and nothing else that needs a submodule or a system
# library. No socket, TLS or thread module. AddressSanitizer and
# UndefinedBehaviorSanitizer as in the N05 netnative variant.
FROZEN_MANIFEST =
MICROPY_PY_FFI = 0
MICROPY_PY_BTREE = 0
MICROPY_PY_SSL = 0
MICROPY_PY_SOCKET = 0
MICROPY_PY_THREAD = 0
MICROPY_USE_READLINE = 0
MICROPY_VFS_FAT = 1
MICROPY_VFS_LFS2 = 0

CFLAGS_EXTRA += -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-sanitize=nonnull-attribute \
	--param asan-use-after-return=0 -fno-omit-frame-pointer -DMP_ASAN=1 -DMP_UBSAN=1
LDFLAGS_EXTRA += -fsanitize=address,undefined --param asan-use-after-return=0
