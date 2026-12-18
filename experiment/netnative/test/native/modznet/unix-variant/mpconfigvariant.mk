# SPDX-License-Identifier: Apache-2.0
#
# Nothing frozen, no feature that needs a submodule or a system library, and
# no socket, TLS or thread module: the native tests get their network and
# clock from fakes, not from the host.
FROZEN_MANIFEST =
MICROPY_PY_FFI = 0
MICROPY_PY_BTREE = 0
MICROPY_PY_SSL = 0
MICROPY_PY_SOCKET = 0
MICROPY_PY_THREAD = 0
MICROPY_USE_READLINE = 0

# The znet binding and its test module run under AddressSanitizer and
# UndefinedBehaviorSanitizer, as MicroPython's own CI builds them. UBSan
# does not recover, so the first report ends the run. MP_ASAN and MP_UBSAN
# tell the port the sanitizers are on, as in tools/ci.sh.
CFLAGS_EXTRA += -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-sanitize=nonnull-attribute \
	--param asan-use-after-return=0 -fno-omit-frame-pointer -DMP_ASAN=1 -DMP_UBSAN=1
LDFLAGS_EXTRA += -fsanitize=address,undefined --param asan-use-after-return=0
