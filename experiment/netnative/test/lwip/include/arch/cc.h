/* Platform glue for the N07 host harness: hosted C11 on Linux. */
#ifndef ZENIBA_LWIP_HOST_ARCH_CC_H
#define ZENIBA_LWIP_HOST_ARCH_CC_H

#include <stdio.h>
#include <stdlib.h>

/* An lwIP assertion ends the run with a message, so a broken invariant
 * fails the check instead of being skipped. */
#define LWIP_PLATFORM_DIAG(x) do { printf x; } while (0)
#define LWIP_PLATFORM_ASSERT(x) do { \
    fprintf(stderr, "lwIP assertion \"%s\" failed at %s:%d\n", x, __FILE__, __LINE__); \
    abort(); \
} while (0)

/* Fixed sequence, so ports and ISNs repeat from run to run. */
unsigned int harness_rand(void);
#define LWIP_RAND() (harness_rand())

#endif
