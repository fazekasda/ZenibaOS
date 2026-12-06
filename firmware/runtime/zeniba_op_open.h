// SPDX-License-Identifier: Apache-2.0
//
// Opening an operation for a guest (task P05): the sequence behind
// _zeniba.after() and _zeniba.listen(). zeniba_runtime.c uses it on the
// badge and tests/unix/zops drives the same code on the unix port with
// allocation faults injected.
//
// The caller owns a handle only once the call returns it as a Python int.
// On the badge that int is a heap object whenever the handle exceeds the
// small-int range (bit 30 set, from the 2**22nd reuse of an entry), so the
// conversion can raise MemoryError after the table entry exists. The entry
// is therefore opened first, the int built next, and only then is the
// callback rooted and a timer armed. If the conversion raises, the entry is
// closed before the exception propagates: no operation, root or timer
// outlives a call that did not return its handle.
//
// Include after py/runtime.h and zeniba_ops.h. ZR_HANDLE_OBJ(handle) builds
// the Python int; it defaults to mp_obj_new_int_from_uint().

#ifndef ZENIBA_OP_OPEN_H
#define ZENIBA_OP_OPEN_H

#ifndef ZR_HANDLE_OBJ
#define ZR_HANDLE_OBJ(handle) mp_obj_new_int_from_uint(handle)
#endif

// `roots` is the slot's ZO_PER_SLOT operation callback roots. A timer is
// armed `delay_us` after now_us() at the time it is armed, repeating every
// `period_us` if nonzero.
static mp_obj_t zr_open_operation(uint8_t slot, uint32_t generation, uint8_t kind, mp_obj_t callback,
    mp_obj_t *roots, uint32_t (*now_us)(void), uint32_t delay_us, uint32_t period_us) {
    if (!mp_obj_is_callable(callback)) {
        mp_raise_TypeError(MP_ERROR_TEXT("callback must be callable"));
    }
    uint32_t opened = 0;
    int rc = zo_open(slot, generation, kind, &opened);
    if (rc == ZO_CLOSED) {
        // The VM is ending: nothing may outlive it.
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("operations closed"));
    }
    if (rc != ZO_OK) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("too many operations"));
    }
    // Nothing outside this call knows the handle yet, so nothing can signal
    // it and no timer is armed: closing the entry undoes the open.
    const uint32_t handle = opened;
    mp_obj_t obj = MP_OBJ_NULL;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        obj = ZR_HANDLE_OBJ(handle);
        nlr_pop();
    } else {
        zo_close(handle, slot, generation);
        roots[ZO_HANDLE_INDEX(handle)] = MP_OBJ_NULL;
        nlr_jump(nlr.ret_val);
    }
    // Rooted before the operation can complete. Its event reaches this
    // slot's dispatcher only after the calling callback returns.
    roots[ZO_HANDLE_INDEX(handle)] = callback;
    if (kind == ZO_KIND_TIMER) {
        zo_arm(handle, generation, now_us(), delay_us, period_us);
    }
    return obj;
}

#endif // ZENIBA_OP_OPEN_H
