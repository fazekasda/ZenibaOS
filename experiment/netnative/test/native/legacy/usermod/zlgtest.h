// SPDX-License-Identifier: Apache-2.0
//
// Included by zeniba_net_legacy.c in the N41 test build only
// (ZNLG_TEST_HEADER). It replaces the string allocation of the transfer
// object, so a test can make it raise after the service created the transfer.
#ifndef ZLGTEST_H
#define ZLGTEST_H
#include <stddef.h>
#include "py/obj.h"
mp_obj_t zlgtest_str_new(const char *data, size_t len);
#define ZNLG_STR_NEW(data, len) zlgtest_str_new((data), (len))
#endif
