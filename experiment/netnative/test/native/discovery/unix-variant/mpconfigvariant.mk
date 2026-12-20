# SPDX-License-Identifier: Apache-2.0
#
# Nothing frozen, no feature that needs a submodule or a system library, and
# no vendor socket, TLS or thread module: the discovery binding gets its
# port hooks and HTTP transport from the model in _zdtest and its mDNS modules
# from the pinned lwIP library linked by run.sh.
FROZEN_MANIFEST =
MICROPY_PY_FFI = 0
MICROPY_PY_BTREE = 0
MICROPY_PY_SSL = 0
MICROPY_PY_SOCKET = 0
MICROPY_PY_THREAD = 0
MICROPY_USE_READLINE = 0

# The binding, modznet, the mDNS modules and the test model run under
# AddressSanitizer and UndefinedBehaviorSanitizer, as MicroPython's own CI
# builds them. UBSan does not recover, so the first report ends the run.
CFLAGS_EXTRA += -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-sanitize=nonnull-attribute \
	--param asan-use-after-return=0 -fno-omit-frame-pointer -DMP_ASAN=1 -DMP_UBSAN=1
LDFLAGS_EXTRA += -fsanitize=address,undefined --param asan-use-after-return=0
