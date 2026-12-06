// SPDX-License-Identifier: Apache-2.0
//
// lwIP binding for zeniba_dns.c on the badge: the pinned lwIP API and the rp2
// port's lwIP lock, which suspends PendSV so lwIP's callbacks cannot run.
// The host test puts its own header of this name first on the include path.
#pragma once

#include "lwip/dns.h"
#include "lwip/err.h"
#include "lwip/ip_addr.h"

// ports/rp2/mpnetworkport.c
extern void lwip_lock_acquire(void);
extern void lwip_lock_release(void);

static inline void zn_dns_lock(void) {
    lwip_lock_acquire();
}

static inline void zn_dns_unlock(void) {
    lwip_lock_release();
}
