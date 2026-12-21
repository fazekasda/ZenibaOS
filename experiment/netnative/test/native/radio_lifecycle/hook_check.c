// SPDX-License-Identifier: Apache-2.0
//
// N89 compile check of the Settings hooks as zeniba_wifi_native.c uses them. Built
// with ZNR_RADIO_LIFECYCLE=0 and =1 by run.sh: both must compile under -Werror.

#include <stddef.h>
#include <stdint.h>

#include "znet_radio_lifecycle.h"

int hook_user(const uint8_t *s, size_t sl, const uint8_t *k, size_t kl, int select) {
    (void)s;
    (void)sl;
    (void)k;
    (void)kl;
    if (select) {
        ZNR_SAVED_SELECTED(s, sl, k, kl);
    } else {
        ZNR_SAVED_CHANGED();
    }
    return 0;
}
