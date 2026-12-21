// SPDX-License-Identifier: Apache-2.0
//
// N89 compile check of the Settings hooks as zeniba_wifi_native.c uses them. Built
// with ZNR_RADIO_LIFECYCLE=0 and =1 by run.sh: both must compile under -Werror.

#include <stddef.h>
#include <stdint.h>

#include "znet_radio_lifecycle.h"

int hook_user(const uint8_t *s, size_t sl, const uint8_t *k, size_t kl, int select) {
    int rc = 0;
    (void)s;
    (void)sl;
    (void)k;
    (void)kl;
    (void)rc;
    (void)select;
    ZNR_SAVED_EDIT(rc, select, s, sl, k, kl);
    ZNR_SAVED_CHANGED_ON_OK(rc);
    ZNR_SAVED_CHANGED_IF(select);
    ZNR_SAVED_CHANGED();
    return 0;
}
