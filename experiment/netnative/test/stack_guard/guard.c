// SPDX-License-Identifier: Apache-2.0
//
// The module under test, with a way to clear its RAM as a chip reset does.

#include GUARD

void guard_forget(void) {
    boot.read = false;
    boot.overflow = false;
    boot.address = 0;
}
