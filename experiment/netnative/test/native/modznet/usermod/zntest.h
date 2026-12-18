// SPDX-License-Identifier: Apache-2.0
//
// Included by modznet.c in the N14 test build only (ZNB_TEST_HEADER).
#ifndef ZNTEST_H
#define ZNTEST_H
#include <stdint.h>
#include "py/obj.h"
mp_obj_t zntest_handle_obj(uint32_t handle);
#define ZNB_HANDLE_OBJ(handle) zntest_handle_obj(handle)
#endif
