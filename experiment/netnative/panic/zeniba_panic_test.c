// SPDX-License-Identifier: Apache-2.0
//
// TEST ONLY (tufty2350-netnative-test-panic): the module that raises the
// injected Rust panic. No other image compiles this file.
#include "py/obj.h"
#include "py/runtime.h"

extern _Noreturn void zeniba_panic_test_inject(void);

static mp_obj_t panic_test_inject(void) {
    zeniba_panic_test_inject();
}
static MP_DEFINE_CONST_FUN_OBJ_0(panic_test_inject_obj, panic_test_inject);

static const mp_rom_map_elem_t panic_test_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zeniba_panic_test) },
    { MP_ROM_QSTR(MP_QSTR_inject), MP_ROM_PTR(&panic_test_inject_obj) },
};
static MP_DEFINE_CONST_DICT(panic_test_globals, panic_test_globals_table);

const mp_obj_module_t zeniba_panic_test_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&panic_test_globals,
};
MP_REGISTER_MODULE(MP_QSTR__zeniba_panic_test, zeniba_panic_test_module);
