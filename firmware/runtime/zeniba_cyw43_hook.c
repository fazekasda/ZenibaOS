// SPDX-License-Identifier: Apache-2.0
//
// The wait hook of the cyw43 driver in the netnative image.
//
// The driver runs CYW43_EVENT_POLL_HOOK while it waits: in cyw43_delay_ms()
// (the join, the power-up) and between the blocks of the firmware download.
// MicroPython's default hook is mp_event_handle_nowait(), which runs the
// scheduler and raises a pending exception (Ctrl-C, a guest's retirement
// SystemExit) with nlr_jump. The driver's callers hold locks across those
// waits: CYW43_THREAD_ENTER (the recursive PendSV mutex) around every
// driver call, and in the native service also the Rust Settings table, whose
// spin lock only opens when its closure returns (ffi/sync.rs). An exception
// raised in the hook jumps past all of them and past the driver's own
// state, and the next call that needs one of those locks spins forever on
// core 0: the soft reset freeze the bench reproduced (a Ctrl-C during
// zeniba_wifi.start(), then Ctrl-D). A scheduled callback run from the hook
// could also call back into zeniba_wifi or the service and wait on its own
// caller's lock.
//
// So this hook raises nothing and runs no Python. A pending exception stays
// pending, and the VM raises it once the call has returned to bytecode; the
// scheduler runs then too. Only the USB device task runs here, so the
// console keeps working through the radio's power-up, which waits several
// hundred milliseconds: on core 0 in thread mode, the core the scheduler
// would have run it on, and not while a Python USB device driver
// (machine.USBDevice) is registered, whose callbacks are Python code.
// experiment/netnative/patches/cyw43-event-hook.patch points the driver's
// hook here in the netnative image only.

#include "py/mpconfig.h"
#include "py/mpstate.h"

#include "zeniba_cyw43_hook.h"

#if defined(MICROPY_HW_ENABLE_USBDEV) && MICROPY_HW_ENABLE_USBDEV
#include <stdint.h>
#include "pico/platform.h"
// From tinyusb's src/device/usbd.h. The header is not on the include path of
// MicroPython's qstr scan of user C modules, so the two are declared here.
bool tud_inited(void);
void tud_task_ext(uint32_t timeout_ms, bool in_isr);
#endif

void zeniba_cyw43_event_hook(void) {
    #if defined(MICROPY_HW_ENABLE_USBDEV) && MICROPY_HW_ENABLE_USBDEV
    static bool running;
    if (running || get_core_num() != 0 || __get_current_exception() != 0 || !tud_inited()) {
        return;
    }
    #if defined(MICROPY_HW_ENABLE_USB_RUNTIME_DEVICE) && MICROPY_HW_ENABLE_USB_RUNTIME_DEVICE
    if (MP_STATE_VM(usbd) != MP_OBJ_NULL) {
        return;
    }
    #endif
    running = true;
    tud_task_ext(0, false);
    running = false;
    #endif
}
