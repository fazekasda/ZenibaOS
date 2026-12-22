// SPDX-License-Identifier: Apache-2.0
// The access point's DHCP server, patched as in the image. The unix port has no
// MICROPY_PY_LWIP, which the file asks for.
#include "py/mpconfig.h"
#undef MICROPY_PY_LWIP
#define MICROPY_PY_LWIP 1
#include "shared/netutils/dhcpserver.c"
