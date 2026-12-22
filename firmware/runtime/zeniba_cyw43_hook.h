// SPDX-License-Identifier: Apache-2.0
//
// The cyw43 driver's wait hook in the netnative image: raises nothing, runs
// no Python. See zeniba_cyw43_hook.c.

#ifndef ZENIBA_CYW43_HOOK_H
#define ZENIBA_CYW43_HOOK_H

void zeniba_cyw43_event_hook(void);

#endif // ZENIBA_CYW43_HOOK_H
