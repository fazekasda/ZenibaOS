/* The one py/mphal.h call dhcpserver.c makes. The harness supplies a fake
 * clock; on the device it is the RP2 port's millisecond tick. */
#ifndef ZENIBA_DHCP_HOST_PY_MPHAL_H
#define ZENIBA_DHCP_HOST_PY_MPHAL_H

#include <stdint.h>

uint32_t mp_hal_ticks_ms(void);

#endif
