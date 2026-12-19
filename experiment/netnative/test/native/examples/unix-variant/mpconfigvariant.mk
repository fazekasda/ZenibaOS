# SPDX-License-Identifier: Apache-2.0
#
# N61: no vendor socket, select, TLS, thread or frozen module. The example
# apps import the managed modules through the staged loader, and znet comes
# from the real N14 modznet binding.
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
