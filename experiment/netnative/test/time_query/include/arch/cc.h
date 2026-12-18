/* Platform glue for the N29 time query harness (a copy of the N23 one):
 * hosted C11 on Linux, or an Arm compile that only needs declarations. */
#ifndef ZENIBA_TIME_QUERY_HOST_ARCH_CC_H
#define ZENIBA_TIME_QUERY_HOST_ARCH_CC_H

#include <stdio.h>
#include <stdlib.h>

/* An lwIP assertion ends the run with a message, so a broken invariant
 * fails the check instead of being skipped. */
#define LWIP_PLATFORM_DIAG(x) do { printf x; } while (0)
#define LWIP_PLATFORM_ASSERT(x) do { \
    fprintf(stderr, "lwIP assertion \"%s\" failed at %s:%d\n", x, __FILE__, __LINE__); \
    abort(); \
} while (0)

/* Fixed sequence, so transaction IDs and source ports repeat. */
unsigned int harness_rand(void);
#define LWIP_RAND() (harness_rand())

#endif
