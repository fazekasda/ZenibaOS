# SPDX-License-Identifier: Apache-2.0
#
# Nothing frozen and no feature that needs a submodule, a system library or
# a host socket: the N79 walk-up app runs against the stub znet, _zeniba and
# sh objects in test_walkup.py.
FROZEN_MANIFEST =
MICROPY_PY_FFI = 0
MICROPY_PY_BTREE = 0
MICROPY_PY_SSL = 0
MICROPY_PY_SOCKET = 0
MICROPY_PY_THREAD = 0
MICROPY_USE_READLINE = 0

# AddressSanitizer and UBSan as the other netnative variants build them.
CFLAGS_EXTRA += -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-sanitize=nonnull-attribute \
	--param asan-use-after-return=0 -fno-omit-frame-pointer -DMP_ASAN=1 -DMP_UBSAN=1
LDFLAGS_EXTRA += -fsanitize=address,undefined --param asan-use-after-return=0
