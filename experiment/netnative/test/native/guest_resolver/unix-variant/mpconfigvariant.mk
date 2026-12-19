# SPDX-License-Identifier: Apache-2.0
#
# N60: no vendor socket, select, TLS, thread or frozen module. The stock
# modules the unbound-import case checks are registered by zngtest.c, while
# the guest ports are built from the staged loader and its models.
FROZEN_MANIFEST =
MICROPY_PY_FFI = 0
MICROPY_PY_BTREE = 0
MICROPY_PY_SSL = 0
MICROPY_PY_SOCKET = 0
MICROPY_PY_SELECT = 0
MICROPY_PY_THREAD = 0
MICROPY_USE_READLINE = 0

CFLAGS_EXTRA += -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-sanitize=nonnull-attribute \
	--param asan-use-after-return=0 -fno-omit-frame-pointer -DMP_ASAN=1 -DMP_UBSAN=1
LDFLAGS_EXTRA += -fsanitize=address,undefined --param asan-use-after-return=0
