// SPDX-License-Identifier: Apache-2.0
//
// The N90 interleaving seam for the lifecycle test. run.sh forces this header into
// the dispatch object only (-include), so the lifecycle source is unchanged. A core
// 1 caller that reaches the armed point pauses there; lifecycle_test.c defines
// lc_hook().

#ifndef RADIO_LIFECYCLE_HOOK_SEAM_H
#define RADIO_LIFECYCLE_HOOK_SEAM_H

void lc_hook(const char *point);

#define ZRD_HOOK(point) lc_hook(point)

#endif
