/* What dhcpserver.c takes from py/mphal.h: the stock server calls
 * mp_hal_ticks_ms; the patched one uses DHCPS_TICKS_MS64, which run.sh maps
 * to harness_ticks_ms64. Both read the harness clock. */
#ifndef ZENIBA_DHCP_HOST_PY_MPHAL_H
#define ZENIBA_DHCP_HOST_PY_MPHAL_H

#include <stdint.h>

uint32_t mp_hal_ticks_ms(void);
uint64_t harness_ticks_ms64(void);

#endif
