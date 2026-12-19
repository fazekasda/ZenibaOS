/* Platform glue for the N45 production service host test: hosted C11 on
 * Linux. An lwIP assertion ends the run with a message, so a broken
 * invariant fails the check instead of being skipped. */
#ifndef ZENIBA_SERVICE_HOST_ARCH_CC_H
#define ZENIBA_SERVICE_HOST_ARCH_CC_H

#include <stdio.h>
#include <stdlib.h>

#define LWIP_PLATFORM_DIAG(x) do { printf x; } while (0)
#define LWIP_PLATFORM_ASSERT(x) do { \
    fprintf(stderr, "lwIP assertion \"%s\" failed at %s:%d\n", x, __FILE__, __LINE__); \
    abort(); \
} while (0)

/* Fixed sequence, so DHCP transaction IDs and DNS source ports repeat. */
unsigned int znsvc_rand(void);
#define LWIP_RAND() (znsvc_rand())

#endif
