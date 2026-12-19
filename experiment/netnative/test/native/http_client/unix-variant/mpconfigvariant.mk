# SPDX-License-Identifier: Apache-2.0
#
# Nothing frozen, no feature that needs a submodule or a system library, and
# no vendor socket, TLS or thread module: the client binding gets its
# transport from the test usermod over the pinned lwIP core and Mbed TLS.
FROZEN_MANIFEST =
MICROPY_PY_FFI = 0
MICROPY_PY_BTREE = 0
MICROPY_PY_SSL = 0
MICROPY_PY_SOCKET = 0
MICROPY_PY_THREAD = 0
MICROPY_USE_READLINE = 0

# The binding and its fixture run under AddressSanitizer and
# UndefinedBehaviorSanitizer, as MicroPython's own CI builds them. UBSan does
# not recover, so the first report ends the run.
CFLAGS_EXTRA += -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-sanitize=nonnull-attribute \
	--param asan-use-after-return=0 -fno-omit-frame-pointer -DMP_ASAN=1 -DMP_UBSAN=1
LDFLAGS_EXTRA += -fsanitize=address,undefined --param asan-use-after-return=0
