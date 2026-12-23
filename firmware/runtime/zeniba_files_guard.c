// SPDX-License-Identifier: Apache-2.0
//
// Core 0 holds the loader's files lock with MicroPython's scheduler locked.
//
// rp2_flash_readblocks() and writeblocks() call mp_event_handle_nowait(), which
// runs scheduled work on core 0 in the middle of a filesystem call: Timer and pin
// callbacks, micropython.schedule() and the queued finalisers. The files lock is
// not recursive, so a callback that imports a package module or reads an asset
// would wait for its own core. A callback that reads the saved networks would
// take the Settings lock under the files lock, the reverse of the order of core 1,
// and both cores would wait. With the scheduler locked that work waits for the
// unlock.
//
// The native images link every use of the lock through here (--wrap), so the
// sources that they share with the V1 image stay as they are. The scheduler and
// its lock are shared by both cores. Core 1 runs no scheduled work, so it takes
// the files lock alone.
//
// In the native images those block calls raise no pending exception and take no
// VM abort (K16, k16-flash-events.patch): both wait for the next bytecode. The
// lock does not stop a hard=True interrupt handler.

#include "py/runtime.h"
#include "pico/multicore.h"
#include "zeniba_loader.h"

void __real_zl_port_files_lock(void);
void __real_zl_port_files_unlock(void);
void __wrap_zl_port_files_lock(void);
void __wrap_zl_port_files_unlock(void);

void __wrap_zl_port_files_lock(void) {
    if (get_core_num() == 0) {
        mp_sched_lock();
    }
    __real_zl_port_files_lock();
}

void __wrap_zl_port_files_unlock(void) {
    __real_zl_port_files_unlock();
    if (get_core_num() == 0) {
        mp_sched_unlock();
    }
}
