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
