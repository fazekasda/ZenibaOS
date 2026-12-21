// SPDX-License-Identifier: Apache-2.0
//
// Host test stub (N86): the three MicroPython types that znet_radio.h names in
// its declarations. The adapter under test never calls MicroPython, so nothing
// else is needed.
#ifndef RADIO_SERVICE_TEST_STUB_PY_OBJ_H
#define RADIO_SERVICE_TEST_STUB_PY_OBJ_H

typedef struct {
    int unused;
} mp_obj_fun_builtin_fixed_t;

typedef struct {
    int unused;
} mp_obj_fun_builtin_var_t;

typedef struct {
    int unused;
} mp_obj_type_t;

#endif
