// SPDX-License-Identifier: Apache-2.0
//
// ZenibaOS runtime adapter for threaded RP2 MicroPython (task P04).
//
// Two persistent dispatch loops share one VM. Core 0 runs `_zeniba.run()`:
// it owns the Rust supervisor, runs foreground callbacks itself and relays
// worker commands through a one-entry mailbox (zeniba_relay.c). Core 1 runs
// `_zeniba.worker_loop()`, started once with `_thread.start_new_thread`, and
// runs worker callbacks. Every Python call happens under nlr_push, so an
// exception lands here and becomes a bounded status for Rust. No Python code
// runs while this file holds a native lock.
//
// The adapter also owns the rules both cores follow around the shared heap.
// The build links it with --wrap for five port functions (see
// micropython.cmake):
//
//   gc_collect           stop-the-world collection: park the other core with
//                        its interrupts masked, keep the collector's own
//                        interrupts masked from the doorbell to the release,
//                        and run no finaliser inside the collection.
//   gc_free, gc_realloc  keep the queue of pending finalisers exact.
//   mp_thread_create     the adapter owns core 1's life cycle: every thread
//                        starts parkable, its stack stays a GC root until
//                        core 1 is reset, and core 1 is reset or reused only
//                        after it has released every lock.
//   mp_thread_deinit     a soft reset stops core 1 only after its thread has
//                        returned.
//
// docs/threaded-vm.md describes the design, the lock order, the measurements
// and the bench procedure.

#include <string.h>
#include "zeniba_panic.h"

#include "py/gc.h"
#include "py/mperrno.h"
#include "py/mphal.h"
#include "py/mpthread.h"
#include "py/runtime.h"
#include "shared/runtime/gchelper.h"

#include "hardware/irq.h"
#include "hardware/sync.h"
#include "hardware/watchdog.h"
#include "pico/multicore.h"
#include "pico/platform.h"
#include "pico/time.h"

#include "zeniba_ipc.h"
#include "zeniba_ipc_py.h"
#include "zeniba_loader.h"
#include "zeniba_ops.h"
#include "zeniba_op_open.h"
#include "zeniba_relay.h"
#include "zeniba_heapsample.h"
#include "zeniba_safepoint.h"
#include "zeniba_supervisor.h"

#if !MICROPY_PY_THREAD || MICROPY_PY_THREAD_GIL
#error "the ZenibaOS runtime needs RP2 threading without a GIL"
#endif
// The finaliser queue walks the finaliser table of one heap area, and a
// weak reference table would need the same treatment.
#if !MICROPY_ENABLE_FINALISER || MICROPY_PY_WEAKREF || MICROPY_GC_SPLIT_HEAP
#error "the ZenibaOS collector supports one heap area with finalisers and no weakref"
#endif
#if !MICROPY_SCHEDULER_STATIC_NODES
#error "the ZenibaOS runtime needs MICROPY_SCHEDULER_STATIC_NODES"
#endif

#define SLOTS 2
// AppRef values 1..ZENIBA_APPS index the registry.
#define ZENIBA_APPS 8
#define STACK_PAINT 0x5aa5c33cu
// How long a collection waits for the other core to park before it gives up
// and collects nothing. See __wrap_gc_collect.
#define PARK_TIMEOUT_US 250000u
// How long a launch waits for core 1 to enable its park interrupt.
#define START_TIMEOUT_US 100000u
// How long a soft reset waits for the core 1 thread to return.
#define RETIRE_TIMEOUT_US 2000000u
#define RETIRE_NUDGE_US 10000u
// Watchdog delay when a retirement times out. The reboot does not wait for
// the console or for any guest code.
#define REBOOT_DELAY_MS 100u
// Unreachable objects whose finaliser waits to run. More are kept alive,
// unfinalised, until a later collection finds room.
#define FINALISE_QUEUE 32

// GC roots. The registry holds app factories and packages (a (root, entry)
// tuple each, see zeniba_loader.h), `instances` the live app object
// of each slot and `contexts` the ctx object passed to its callbacks. A slot's
// entries are set by its dispatcher at launch and cleared at stop. The
// finaliser queue holds unreachable objects whose __del__ has not run yet, and
// `finalising` the one whose __del__ is running. `retire_exc` is the
// SystemExit a soft reset raises in a core 1 thread. `core1_stack` and
// `core1_arg` keep the stack and argument of the last core 1 thread alive
// from its launch until core 1 is reset, whatever core 1 is doing.
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_registry[8]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_instances[2]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_contexts[2]);
// The Python callback of each outstanding operation (zeniba_ops.h), indexed
// by slot * ZO_PER_SLOT + the handle's index. Set and cleared by the slot's
// own dispatcher thread.
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_op_callbacks[16]);
MP_REGISTER_ROOT_POINTER(void *zeniba_finalise_queue[32]);
MP_REGISTER_ROOT_POINTER(void *zeniba_finalising);
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_retire_exc);
MP_REGISTER_ROOT_POINTER(void *zeniba_core1_stack);
MP_REGISTER_ROOT_POINTER(void *zeniba_core1_arg);

extern uint8_t __StackTop, __StackBottom;

// Wrapped functions, provided by the port, py/gc.c and the Pico SDK.
void __real_gc_free(void *ptr);
void *__real_gc_realloc(void *ptr, size_t n_bytes, bool allow_move);
void __real_mp_thread_deinit(void);
// ports/rp2/pendsv.c
void pendsv_init(void);
uintptr_t gc_helper_get_regs_and_sp(uintptr_t *regs);
#if MICROPY_HW_USB_CDC
// TinyUSB device CDC, linked by the port. User C modules do not get its
// include path.
bool tud_inited(void);
bool tud_cdc_n_connected(uint8_t itf);
uint32_t tud_cdc_n_write(uint8_t itf, void const *buffer, uint32_t bufsize);
uint32_t tud_cdc_n_write_flush(uint8_t itf);
#endif
// The experiment build calls these from ports/rp2/main.c: the first at
// soft_reset_exit, the second right after mp_init().
void zeniba_soft_reset_begin(void);
void zeniba_vm_ready(void);

typedef struct {
    // Instance whose execution context exists, from Launch to Stop. 0 if none.
    uint32_t generation;
    uint32_t launches;
    uint32_t events;
    uint32_t stops;
    uint32_t raised;
    uint32_t exits;
    uint32_t max_callback_us;
    uint32_t last_error;
    qstr last_error_type;
    // Operations a Stop cancelled, and operation events dropped because
    // their handle was no longer live.
    uint32_t ops_cancelled;
    uint32_t ops_stale;
} slot_stats_t;

typedef struct {
    // Instance bound to the thread running on this core, or generation 0.
    volatile uint8_t slot;
    volatile uint32_t generation;
    // Thread state of the dispatcher that owns this core.
    void *volatile thread;
    // Native locks this core holds. Python must not run unless it is 0.
    volatile uint32_t locks_held;
    // Painted stack region, low to high.
    uint32_t *paint_lo;
    uint32_t *paint_hi;
    uint32_t *top;
    // Last measured stack peak.
    uint32_t peak;
    // Rule violations seen on this core. Only this core writes them.
    uint32_t lock_violations;
    uint32_t wrong_core;
    uint32_t refused;
} core_state_t;

// What core 0 reports about core 1. Core 1 fills it in and copies it into
// `worker_telemetry` under the mailbox lock, so stats() never reads a
// half-written record.
typedef struct {
    slot_stats_t slot;
    uint32_t stack_size;
    uint32_t stack_peak;
    uint32_t stack_base;
    uint32_t lock_violations;
    uint32_t wrong_core;
    uint32_t refused;
} telemetry_t;

// Collection counters of one collecting core. Written only while holding the
// GC mutex.
typedef struct {
    // Collections that ran: with the other core parked, and of those the
    // ones whose peer was inside a callback when it acknowledged the park;
    // with core 1 not running.
    uint32_t parked;
    uint32_t parked_busy;
    uint32_t alone;
    // Collections refused: core 1 started but cannot be parked yet; the
    // other core did not park in time; requested during a collection.
    uint32_t refused;
    uint32_t timed_out;
    uint32_t nested;
    uint32_t max_us;
    uint32_t park_max_us;
    // Longest time with both cores' interrupts masked.
    uint32_t stopped_max_us;
    // Collections whose root mark overflowed the mark stack and was
    // finished by rescanning the heap before the finaliser harvest.
    uint32_t mark_overflows;
} gc_stats_t;

// Finaliser counters. Written only while holding the GC mutex, except `run`
// and `deferred`, which only core 0 writes.
typedef struct {
    uint32_t queued;
    uint32_t retained;
    uint32_t run;
    uint32_t forgotten;
    uint32_t skipped;
    uint32_t deferred;
} fin_stats_t;

static const mp_obj_base_t exit_obj = {&mp_type_object};

static slot_stats_t slots[SLOTS];
static core_state_t cores[2];
static telemetry_t worker_telemetry;
static spin_lock_t *box_lock;

// Core 0 only.
static bool initialized;
static bool in_loop;
static bool registry_frozen;
static bool interrupt_pending;
// The last gc_info() sample. zeniba_heapsample.h says when it is taken.
static zh_heap_t heap_sample;
static mp_sched_node_t relay_node;
static mp_sched_node_t finalise_node;
static bool finalise_running;

// ---- core 1 life cycle ----
//
// ZS_CORE1_* in zeniba_safepoint.h. Every core 1 thread starts in
// zeniba_core1_entry, whatever function _thread was given, and the collector
// trusts nothing else about core 1.
static volatile uint32_t core1_state;
// The thread function and argument mp_thread_create() was given.
static void *(*core1_thread_fn)(void *);
static void *core1_thread_arg;
// Set by a soft reset: the worker loop returns at its next idle point.
static volatile bool core1_retire;
// ZS_VM_* in zeniba_safepoint.h. Launches are open only in ZS_VM_LIVE: not
// before the first mp_init() returns, and not from the start of a soft reset
// until the next VM's mp_init() has returned. Old-VM Python runs during the
// whole teardown (dupterm writes during the banner, callbacks dispatched
// while mp_usbd_deinit() waits, finalisers in gc_sweep_all()), and none of
// it may start a thread. Written and read on core 0 only.
static volatile uint32_t vm_phase;
// Counters since boot. A soft reset keeps them.
static uint32_t core1_launches, core1_retires, core1_start_timeouts;

// ---- stop-the-world state ----
//
// park_bell is claimed once per boot and survives soft resets, like box_lock.
static int park_bell = -1;
// Epoch the core must park under, or 0. Written by the collecting core.
static volatile uint32_t park_request[2];
// Epoch the core is parked under, or 0. Written by the core itself.
static volatile uint32_t park_ack[2];
// Whether the core was inside a callback when it parked.
static volatile bool park_busy[2];
// Set by a soft reset on core 0: core 1's next park interrupt raises
// retire_exc in its thread if that thread is still running.
static volatile bool retire_inject;
// True while the collector marks and sweeps.
static volatile bool world_stopped;
// Guarded by the GC mutex.
static uint32_t park_epoch;
static uint32_t collector; // 1 + the collecting core, or 0
static gc_stats_t gc_stats[2];
static fin_stats_t fin_stats;
static volatile uint32_t fin_count;
// Collections asked for from an interrupt handler, per core. Refused.
static volatile uint32_t gc_irq_refused[2];

static inline uint32_t core(void) {
    return get_core_num();
}

// The port's core1_entry: non-NULL from a launch until core 1 has released
// every lock and settled in its RAM loop. rp2_flash.c locks core 1 out of
// flash writes while it is set, and mp_thread_begin_atomic_section() takes
// its cross-core mutex.
static inline bool core1_entry_set(void) {
    return *(volatile core_entry_func_t *)&core1_entry != NULL;
}

static inline bool core1_reusable(void) {
    return zs_core1_reusable(core1_entry_set(), core1_state);
}

// ---- native locks ----

static uint32_t lock_box(void) {
    uint32_t irq = spin_lock_blocking(box_lock);
    cores[core()].locks_held++;
    return irq;
}

static void unlock_box(uint32_t irq) {
    cores[core()].locks_held--;
    spin_unlock(box_lock, irq);
}

_Static_assert(ZO_SLOTS == SLOTS && ZL_SLOTS == SLOTS, "one context per slot");
_Static_assert(ZO_SLOTS * ZO_PER_SLOT == 16, "zeniba_op_callbacks size");

// The operation table (zeniba_ops.c) is shared by both cores: a guest arms
// and cancels its own operations on its own core, and core 0 posts their
// completions. The mailbox spin lock guards it; no table call allocates or
// runs Python. Before the first init() claims that lock, core 1 has never
// run and the table is closed, so masking core 0's interrupts is enough; the
// cold boot zeniba_vm_ready() reaches the table that way.
uint32_t zo_port_lock(void) {
    if (box_lock == NULL) {
        return save_and_disable_interrupts();
    }
    return lock_box();
}

void zo_port_unlock(uint32_t state) {
    if (box_lock == NULL) {
        restore_interrupts(state);
        return;
    }
    unlock_box(state);
}

// The IPC table (zeniba_ipc.c) is shared the same way: a client on either
// core queues requests, a server on either core takes and answers them, and
// core 0 expires deadlines. It takes the same lock and never calls the
// operation table while holding it. It is used only after init().
uint32_t zi_port_lock(void) {
    return zo_port_lock();
}

void zi_port_unlock(uint32_t state) {
    zo_port_unlock(state);
}

bool zi_port_signal(uint32_t handle) {
    return zo_signal(handle) == ZO_OK;
}

bool zi_port_live(uint32_t handle, uint8_t slot, uint32_t generation) {
    return zo_live(handle, slot, generation);
}

// zi_poll() runs on core 0 in run(), the only place it may call Rust.
bool zi_port_instance(uint8_t slot, uint32_t generation) {
    return zeniba_sv_occupant(slot) == generation;
}

// The loader's filesystem calls. Both dispatchers load package modules and
// read assets, and the vendor VFS has no lock of its own, so they take turns.
// A blocking SDK mutex: a waiting core keeps its interrupts enabled and
// parks for a collection like any other. Created once per boot, like
// box_lock. Never held while guest code runs.
static mp_thread_mutex_t files_mutex;
static bool files_mutex_ready;

void zl_port_files_lock(void) {
    mp_thread_mutex_lock(&files_mutex, 1);
    cores[core()].locks_held++;
}

void zl_port_files_unlock(void) {
    cores[core()].locks_held--;
    mp_thread_mutex_unlock(&files_mutex);
}

// The slot of the instance whose callback runs on the calling thread. An
// import resolves against that instance's package only on its dispatcher
// thread, so system code and any other thread keep the default importer.
int zl_port_current_slot(void) {
    const core_state_t *c = &cores[core()];
    if (c->generation == 0 || c->thread != mp_thread_get_state()) {
        return -1;
    }
    return c->slot;
}

// Inlined, so core 1's departure runs from RAM up to the mutex functions,
// which the SDK and the port place in RAM.
static inline __attribute__((always_inline)) void gc_lock_mutex(void) {
    mp_thread_recursive_mutex_lock(&MP_STATE_MEM(gc_mutex), 1);
}

static inline __attribute__((always_inline)) void gc_unlock_mutex(void) {
    mp_thread_recursive_mutex_unlock(&MP_STATE_MEM(gc_mutex));
}

// ---- parking ----
//
// The collector parks the other core through a lowest-priority SIO doorbell
// interrupt. The handler masks every interrupt on that core before it
// acknowledges, so no handler of any priority, Python hard IRQs included,
// runs there until the collector lets it go:
//
//   1. The collector holds the GC mutex, so the other core cannot allocate,
//      free or start its own collection.
//   2. It masks its own interrupts, writes a fresh epoch to
//      park_request[peer] and rings the doorbell.
//      The doorbell has the lowest priority, so it enters only from thread
//      mode, after every other handler has returned, and never inside code
//      that runs with interrupts masked, such as a spin lock section.
//   3. The handler masks interrupts. The hardware has pushed r0-r3, r12, lr
//      and pc onto the interrupted stack, and park_here() stores r4-r11 in a
//      local array on the same stack. It records whether the core was inside
//      a callback and publishes the epoch in park_ack[peer].
//   4. The collector, whose interrupts have been masked since before step 2,
//      collects. Nothing else runs on either core until it is done.
//   5. It clears park_request[peer] and signals the event, and only then
//      unmasks. The peer unmasks and returns from the interrupt.

static void __not_in_flash_func(park_here)(uint32_t me, uint32_t epoch) {
    gc_helper_regs_t regs;
    gc_helper_get_regs_and_sp(regs);
    park_busy[me] = cores[me].generation != 0;
    __dmb();
    park_ack[me] = epoch;
    __dmb();
    __sev();
    while (park_request[me] == epoch) {
        __wfe();
    }
    __dmb();
    park_ack[me] = 0;
    // The spilled registers stay in this frame until the collector is done.
    __asm volatile ("" : : "r" (regs) : "memory");
}

// A soft reset asks core 1's thread to raise SystemExit. Only core 1 itself
// can tell whether that thread still runs: modthread's thread_entry keeps the
// thread state in its own frame, so the state is live exactly while it lies
// above the interrupted stack pointer. Below it, the frame has returned and
// the memory belongs to whatever ran since.
static void __not_in_flash_func(retire_inject_here)(const uint32_t *frame, uint32_t exc_return) {
    mp_obj_t exc = MP_STATE_VM(zeniba_retire_exc);
    mp_state_thread_t *ts = (mp_state_thread_t *)core_state[1];
    // Thread mode on the main stack is the only case the SDK uses.
    if (exc == MP_OBJ_NULL || ts == NULL || (exc_return & 0x4u) != 0) {
        return;
    }
    // Basic frame 8 words, frame with FP state 26 words, plus the alignment
    // word the hardware may have inserted (stacked xPSR bit 9).
    uintptr_t sp = (uintptr_t)frame + ((exc_return & 0x10u) ? 32u : 104u) + (((frame[7] >> 9) & 1u) ? 4u : 0u);
    if ((uintptr_t)ts < sp) {
        return;
    }
    ts->mp_pending_exception = exc;
}

void __not_in_flash_func(zeniba_park_isr_c)(const uint32_t * frame, uint32_t exc_return) {
    uint32_t me = core();
    multicore_doorbell_clear_current_core((uint)park_bell);
    __dmb();
    if (me == 1 && retire_inject) {
        retire_inject = false;
        retire_inject_here(frame, exc_return);
    }
    uint32_t epoch = park_request[me];
    if (epoch != 0) {
        uint32_t irq = save_and_disable_interrupts();
        park_here(me, epoch);
        restore_interrupts(irq);
    }
}

// The vector entry passes the exception frame and EXC_RETURN on.
static void __attribute__((naked)) __not_in_flash_func(park_isr)(void) {
    __asm volatile (
        "mrs r0, msp\n"
        "mov r1, lr\n"
        "b zeniba_park_isr_c\n"
        );
}

// Lets the other core park this one. The vector table is shared, so the
// handler is installed once; priority and enable are per core.
static void park_enable_this_core(void) {
    uint irq = multicore_doorbell_irq_num((uint)park_bell);
    irq_set_priority(irq, PICO_LOWEST_IRQ_PRIORITY);
    multicore_doorbell_clear_current_core((uint)park_bell);
    irq_set_enabled(irq, true);
}

// Core 0, before core 1 can run anything.
static void park_setup(void) {
    if (park_bell < 0) {
        park_bell = multicore_doorbell_claim_unused(0x3, true);
    }
    uint irq = multicore_doorbell_irq_num((uint)park_bell);
    if (irq_get_exclusive_handler(irq) != park_isr) {
        irq_set_exclusive_handler(irq, park_isr);
    }
    park_enable_this_core();
}

// Rings the peer and waits for it to park. Returns the epoch, or 0 if it did
// not park within PARK_TIMEOUT_US, in which case the request is withdrawn
// before it returns. The caller has masked its own interrupts (see
// park_and_collect()) and keeps them masked until after release_peer().
static uint32_t __noinline park_peer(uint32_t peer, uint32_t began) {
    park_epoch = park_epoch + 1 == 0 ? 1 : park_epoch + 1;
    uint32_t epoch = park_epoch;
    park_request[peer] = epoch;
    __dmb();
    multicore_doorbell_set_other_core((uint)park_bell);
    while (park_ack[peer] != epoch) {
        if (time_us_32() - began >= PARK_TIMEOUT_US) {
            park_request[peer] = 0;
            __dmb();
            __sev();
            return 0;
        }
        tight_loop_contents();
    }
    __dmb();
    return epoch;
}

static void __noinline release_peer(uint32_t peer) {
    __dmb();
    park_request[peer] = 0;
    __dmb();
    __sev();
}

// ---- finaliser queue ----
//
// The pinned collector runs every finaliser inside the sweep, on the
// collecting core, with the GC mutex held. A finaliser may take any lock: a
// socket's close takes the PendSV/lwIP mutex, a file's close may write flash,
// and a TLS or VFS object may call guest Python. Running one while the other
// core is parked, or while it waits for the GC mutex, deadlocks if that core
// holds the lock. So the collector runs none. It queues each unreachable
// object that has a finaliser, keeps it and what it references alive, and
// core 0 runs the __del__ methods later from system context with no lock
// held and both cores running. A queued object keeps its finaliser bit until
// its __del__ starts, so a soft reset's gc_sweep_all() still finalises
// anything left in the queue.

static void *block_ptr(size_t block) {
    return MP_STATE_MEM(area).gc_pool_start + block * MICROPY_BYTES_PER_GC_BLOCK;
}

static bool fin_offer(void *ctx, size_t block) {
    (void)ctx;
    return zs_finq_push(MP_STATE_VM(zeniba_finalise_queue), &fin_count, FINALISE_QUEUE, block_ptr(block));
}

static void fin_mark(void *ctx, size_t block) {
    (void)ctx;
    void *ptr = block_ptr(block);
    gc_collect_root(&ptr, 1);
}

// With the GC mutex held. Removes `ptr` from the queue, because it is being
// freed or moved explicitly.
static void fin_forget(void *ptr) {
    if (zs_finq_forget(MP_STATE_VM(zeniba_finalise_queue), &fin_count, ptr)) {
        fin_stats.forgotten++;
    }
}

// Empties the queue of one heap's lifetime. Callers run on core 0 with
// core 1 off and reset.
static inline __attribute__((always_inline)) void fin_queue_clear(void) {
    gc_lock_mutex();
    zs_finq_clear(MP_STATE_VM(zeniba_finalise_queue), &fin_count, FINALISE_QUEUE);
    MP_STATE_VM(zeniba_finalising) = NULL;
    gc_unlock_mutex();
}

// Every gc_free() outside py/gc.c reaches this. A finaliser may free an
// object that is also queued; its block can then be reused before the queue
// gets to it.
void __wrap_gc_free(void *ptr) {
    if (ptr != NULL && fin_count != 0 && __get_current_exception() == 0) {
        gc_lock_mutex();
        fin_forget(ptr);
        gc_unlock_mutex();
    }
    __real_gc_free(ptr);
}

// gc_realloc() frees the old block of a moved object inside py/gc.c, so it is
// wrapped too. A queued object that is resized is forgotten. It keeps its
// finaliser bit, so the next collection queues it again if it is still
// unreachable.
void *__wrap_gc_realloc(void *ptr, size_t n_bytes, bool allow_move) {
    if (ptr != NULL && fin_count != 0 && __get_current_exception() == 0) {
        gc_lock_mutex();
        fin_forget(ptr);
        gc_unlock_mutex();
    }
    return __real_gc_realloc(ptr, n_bytes, allow_move);
}

static void run_finaliser(void *ptr) {
    mp_obj_base_t *obj = (mp_obj_base_t *)ptr;
    if (obj->type == NULL) {
        return;
    }
    // As gc_sweep_run_finalisers() does it.
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t dest[2];
        mp_load_method_maybe(MP_OBJ_FROM_PTR(obj), MP_QSTR___del__, dest);
        if (dest[0] != MP_OBJ_NULL) {
            mp_sched_lock();
            mp_call_function_1_protected(dest[0], dest[1]);
            mp_sched_unlock();
        }
        nlr_pop();
    }
}

// Runs the queued finalisers. Core 0, system context only: from run() between
// callbacks or from the scheduler outside run(). Inside a foreground callback
// it does nothing, and run() picks the queue up after the callback.
static void finalise_pending(void) {
    if (core() != 0 || finalise_running || fin_count == 0) {
        return;
    }
    if (cores[0].generation != 0) {
        fin_stats.deferred++;
        return;
    }
    finalise_running = true;
    const mp_state_mem_area_t *area = &MP_STATE_MEM(area);
    const zs_heap_t heap = {
        .atb = area->gc_alloc_table_start,
        .ftb = area->gc_finaliser_table_start,
    };
    for (;;) {
        gc_lock_mutex();
        void *ptr = zs_finq_take(MP_STATE_VM(zeniba_finalise_queue), &fin_count);
        if (ptr == NULL) {
            gc_unlock_mutex();
            break;
        }
        // The block must still be the unreachable object the collector
        // queued. The check cannot tell it from a later object at the same
        // address, so the queue never holds a freed address: fin_forget()
        // drops explicit frees, the sweep frees no queued object, and
        // zeniba_vm_ready() clears the queue when the heap is swept for a
        // new VM.
        size_t block = 0;
        bool ok = zs_fin_runnable(&heap, area->gc_pool_start, area->gc_pool_end, MICROPY_BYTES_PER_GC_BLOCK, ptr, &block);
        if (ok) {
            zs_ftb_clear(area->gc_finaliser_table_start, block);
            MP_STATE_VM(zeniba_finalising) = ptr;
        } else {
            fin_stats.skipped++;
        }
        gc_unlock_mutex();
        if (ok) {
            run_finaliser(ptr);
            MP_STATE_VM(zeniba_finalising) = NULL;
            fin_stats.run++;
        }
    }
    finalise_running = false;
}

static void finalise_node_cb(mp_sched_node_t *node) {
    (void)node;
    finalise_pending();
}

// ---- stop-the-world collection ----

// Rescans the children of a marked head, as gc_mark_subtree() does for the
// pinned gc_deal_with_stack_overflow(). gc_collect_root() marks and traces
// every unmarked head the block points to.
static void fin_rescan(void *ctx, size_t block, size_t n_blocks) {
    (void)ctx;
    gc_collect_root((void **)block_ptr(block), n_blocks * MICROPY_BYTES_PER_GC_BLOCK / sizeof(void *));
}

// The port's gc_collect() (ports/rp2/main.c), with the finaliser harvest
// between the mark and the sweep. The derivation checks that the port's body
// still matches. The root mark is finished, overflow included, before the
// harvest, so an unmarked block with a finaliser is garbage even when the
// mark stack overflows on every collection.
static void collect_stopped(gc_stats_t *g) {
    gc_collect_start();
    gc_helper_collect_regs_and_stack();
    mp_thread_gc_others();
    mp_state_mem_area_t *area = &MP_STATE_MEM(area);
    zs_heap_t heap = {
        .atb = area->gc_alloc_table_start,
        .ftb = area->gc_finaliser_table_start,
        #if MICROPY_GC_NO_SCAN
        .ntb = area->gc_no_scan_table_start,
        #endif
        .last_used_block = area->gc_last_used_block,
    };
    if (zs_finish_mark(&heap, &MP_STATE_MEM(gc_stack_overflow), fin_rescan, NULL) != 0) {
        g->mark_overflows++;
    }
    zs_harvest_t h = zs_harvest(&heap, MP_STATE_MEM(gc_stack_overflow) != 0, fin_offer, fin_mark, NULL);
    fin_stats.queued += h.queued;
    fin_stats.retained += h.retained;
    gc_collect_end();
}

// The mark, harvest and sweep. The caller has masked this core's interrupts.
static void __noinline collect_masked(gc_stats_t *g) {
    world_stopped = true;
    uint32_t stopped = time_us_32();
    collect_stopped(g);
    stopped = time_us_32() - stopped;
    world_stopped = false;
    if (stopped > g->stopped_max_us) {
        g->stopped_max_us = stopped;
    }
}

// The whole park transaction runs with this core's interrupts masked: the
// request and the wait, a timeout and its withdrawal, the collection and the
// release. A handler on this core, a Python hard IRQ for example, could
// otherwise start a flash write while the peer is parked. The SDK's lockout
// pushes its request into the parked core's FIFO and waits for an echo that
// core sends only after its release, which never comes, because the
// collector is the one waiting. The mask also covers this core's SIO FIFO
// interrupt, so this core cannot become the lockout victim of a peer that
// then parks.
//
// Progress while masked: the peer parks from thread mode whenever its
// interrupts are enabled, including while it waits for the GC mutex or for
// the acknowledgement of a lockout it started itself, which this core
// answers after the unmask. A peer that cannot park, because its interrupts
// are masked or it is inside a handler (for example a hard IRQ waiting for
// this core's lockout echo), needs nothing from this core to keep running,
// and park_peer() withdraws after PARK_TIMEOUT_US. time_us_32() reads the
// timer directly, so the timeout runs with interrupts masked.
//
// Returns false if the peer did not park.
static bool __noinline park_and_collect(gc_stats_t *g, uint32_t peer, uint32_t began) {
    uint32_t irq = save_and_disable_interrupts();
    uint32_t epoch = park_peer(peer, began);
    if (epoch != 0) {
        uint32_t latency = time_us_32() - began;
        if (latency > g->park_max_us) {
            g->park_max_us = latency;
        }
        g->parked++;
        if (park_busy[peer]) {
            g->parked_busy++;
        }
        collect_masked(g);
        release_peer(peer);
    }
    restore_interrupts(irq);
    return epoch != 0;
}

// Every caller of gc_collect() outside the port's main.c reaches this instead:
// gc_alloc() when the heap is full or past its threshold, gc.collect(),
// pyexec and the TLS module. The audit checks the call sites.
void __wrap_gc_collect(void) {
    uint32_t me = core(), peer = 1 - me;
    if (__get_current_exception() != 0) {
        // A handler may have interrupted this core inside gc_alloc(), and
        // the recursive GC mutex would let it in.
        gc_irq_refused[me] = gc_irq_refused[me] + 1;
        return;
    }
    gc_lock_mutex();
    gc_stats_t *g = &gc_stats[me];
    if (collector != 0) {
        g->nested++;
        gc_unlock_mutex();
        return;
    }
    collector = me + 1;
    uint32_t began = time_us_32();
    bool collected = false;
    switch (zs_collect_plan(me, core1_state)) {
        case ZS_COLLECT_ALONE: {
            g->alone++;
            uint32_t irq = save_and_disable_interrupts();
            collect_masked(g);
            restore_interrupts(irq);
            collected = true;
            break;
        }
        case ZS_COLLECT_PARK:
            collected = park_and_collect(g, peer, began);
            if (!collected) {
                // The peer has interrupts masked for too long, for example
                // allocating inside machine.disable_irq(). Collecting now
                // would be unsafe, so collect nothing. gc_alloc() then
                // reports MemoryError instead of freeing live objects.
                g->timed_out++;
            }
            break;
        default:
            g->refused++;
            break;
    }
    if (collected) {
        uint32_t took = time_us_32() - began;
        if (took > g->max_us) {
            g->max_us = took;
        }
    }
    collector = 0;
    bool pending = fin_count != 0;
    gc_unlock_mutex();
    if (pending) {
        mp_sched_schedule_node(&finalise_node, finalise_node_cb);
    }
}

// ---- core 1 launch, departure and retirement ----
//
// The adapter replaces mp_thread_create() and owns core 1's life cycle. The
// port's version cleared core1_entry as soon as the thread function
// returned, while core 1 still ran flash code and had yet to take and
// release the GC mutex, so a new thread could reset core 1 while it held
// that mutex. It also stopped rooting core 1's stack at that point, while
// core 1 still ran on it.

// Core 1 after its thread has returned, with interrupts masked: it holds no
// lock and runs only this loop from RAM until core 0 resets it. A core 0
// flash write that saw core1_entry set just before core 1 cleared it still
// expects a lockout acknowledgement, so the loop echoes every FIFO word
// back. Core 1 executes nothing from flash here, so the echo is enough.
static void __attribute__((noreturn)) __not_in_flash_func(core1_idle)(void) {
    for (;;) {
        if (sio_hw->fifo_st & SIO_FIFO_ST_VLD_BITS) {
            uint32_t word = sio_hw->fifo_rd;
            while (!(sio_hw->fifo_st & SIO_FIFO_ST_RDY_BITS)) {
                tight_loop_contents();
            }
            sio_hw->fifo_wr = word;
            __sev();
        } else {
            __wfe();
        }
    }
}

// Every core 1 thread runs here. The steps after the thread function
// returns follow ZS_DEPART_* in zeniba_safepoint.h.
static void __not_in_flash_func(zeniba_core1_entry)(void) {
    // What mpthreadport's core1_entry_wrapper did.
    multicore_lockout_victim_init();
    pendsv_init();
    park_enable_this_core();
    __dmb();
    core1_state = ZS_CORE1_RUNNING;
    __dmb();
    __sev();
    core1_thread_fn(core1_thread_arg);
    // ZS_DEPART_RETURNED. core1_entry stays set, so flash writes still lock
    // this core out, and the stack stays rooted.
    // ZS_DEPART_GC_LOCKED: no collection runs from here until the release,
    // and this core parks normally while it waits.
    gc_lock_mutex();
    // ZS_DEPART_UNPARKABLE
    irq_set_enabled(multicore_doorbell_irq_num((uint)park_bell), false);
    multicore_doorbell_clear_current_core((uint)park_bell);
    core_state[1] = NULL;
    park_request[1] = 0;
    park_ack[1] = 0;
    __dmb();
    // ZS_DEPART_OFF: collectors from now on collect alone.
    core1_state = ZS_CORE1_OFF;
    __dmb();
    // ZS_DEPART_MASKED: RAM code only from here.
    (void)save_and_disable_interrupts();
    // ZS_DEPART_GC_RELEASED
    gc_unlock_mutex();
    __dmb();
    // ZS_DEPART_ENTRY_CLEAR: core 0 may reset this core from now on.
    *(volatile core_entry_func_t *)&core1_entry = NULL;
    __dmb();
    __sev();
    // ZS_DEPART_IDLE
    core1_idle();
}

// Waits briefly for a departing core 1, which needs no help from core 0
// once it is OFF. Returns whether core 1 is reusable.
static bool core1_wait_reusable(uint32_t timeout_us) {
    uint32_t began = time_us_32();
    while (!core1_reusable()) {
        if (core1_state != ZS_CORE1_OFF || time_us_32() - began >= timeout_us) {
            return false;
        }
        tight_loop_contents();
    }
    __dmb();
    return true;
}

// modthread.c's _thread.start_new_thread() calls this on core 0 or on a
// core 1 thread. Same contract as the port's version.
mp_uint_t __wrap_mp_thread_create(void *(*entry)(void *), void *arg, size_t *stack_size) {
    if (!zs_launch_allowed(vm_phase, core()) || !core1_wait_reusable(START_TIMEOUT_US)) {
        mp_raise_msg(&mp_type_OSError, MP_ERROR_TEXT("core1 in use"));
    }
    if (*stack_size == 0) {
        *stack_size = 4096;
    } else if (*stack_size < 2048) {
        *stack_size = 2048;
    }
    size_t words = *stack_size / sizeof(uint32_t);
    size_t bytes = words * sizeof(uint32_t);
    // May collect. Core 1 is OFF, so the collection runs alone, and the
    // previous thread's stack is still a root.
    uint32_t *stack = m_new(uint32_t, words);
    // The exception a soft reset raises in this thread, allocated while
    // core 1 is still off.
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        MP_STATE_VM(zeniba_retire_exc) = mp_obj_new_exception(&mp_type_SystemExit);
        nlr_pop();
    } else {
        MP_STATE_VM(zeniba_retire_exc) = MP_OBJ_FROM_PTR(&MP_STATE_VM(mp_kbd_exception));
    }
    park_setup();
    // Core 1 is reusable: it holds nothing and runs core1_idle(), or it has
    // never run or was reset.
    multicore_reset_core1();
    MP_STATE_VM(zeniba_core1_stack) = stack;
    MP_STATE_VM(zeniba_core1_arg) = arg;
    core1_thread_fn = entry;
    core1_thread_arg = arg;
    core_state[1] = NULL;
    park_request[1] = 0;
    park_ack[1] = 0;
    core1_retire = false;
    retire_inject = false;
    core1_launches++;
    __dmb();
    // The usable size the thread sees, as the port: 512 bytes of room to
    // recover from hitting the limit. modthread's thread_entry reads it on
    // core 1 for mp_stack_set_limit(), so it is published before the launch.
    // The SDK gets the whole allocation, and the root above keeps all of it
    // alive and scanned.
    *stack_size = bytes - 512;
    // Set before core 1 runs, as the port did, so flash writes lock it out
    // and atomic sections take the cross-core mutex.
    *(volatile core_entry_func_t *)&core1_entry = entry;
    core1_state = ZS_CORE1_STARTING;
    __dmb();
    multicore_launch_core1_with_stack(zeniba_core1_entry, stack, bytes);
    uint32_t began = time_us_32();
    while (core1_state != ZS_CORE1_RUNNING) {
        if (time_us_32() - began >= START_TIMEOUT_US) {
            // Collections refuse to run until core 1 can be parked.
            core1_start_timeouts++;
            break;
        }
        tight_loop_contents();
    }
    return 2;
}

// Waits until core 1 is reusable. A worker loop returns at its next idle
// point. Any thread inside Python gets SystemExit at its next pending check,
// delivered by core 1 itself (retire_inject_here). Returns false if core 1
// is still not reusable after RETIRE_TIMEOUT_US.
static bool core1_retire_thread(void) {
    if (core() != 0 || core1_reusable()) {
        return true;
    }
    core1_retires++;
    core1_retire = true;
    __dmb();
    uint32_t began = time_us_32(), nudged = began - RETIRE_NUDGE_US;
    while (!core1_reusable()) {
        uint32_t now = time_us_32();
        if (now - began >= RETIRE_TIMEOUT_US) {
            return false;
        }
        if (now - nudged >= RETIRE_NUDGE_US && core1_state == ZS_CORE1_RUNNING) {
            // Again every 10 ms: guest code may catch one SystemExit.
            nudged = now;
            retire_inject = true;
            __dmb();
            multicore_doorbell_set_other_core((uint)park_bell);
        }
        __sev();
        tight_loop_contents();
    }
    __dmb();
    return true;
}

// A thread that does not return in time may hold a lock or be halfway
// through a shared structure. Continuing after a reset of core 1 could leave
// core 0 waiting forever, so reboot the chip instead.
//
// Nothing guest-reachable runs before the watchdog is armed, and nothing
// after it can delay the reboot. This core masks its interrupts first, so no
// guest handler runs here. Core 1 runs guest code until its reset and could
// feed or reprogram the watchdog meanwhile, so the watchdog is armed again
// once core 1 sits in the boot ROM. Only then is the message written, straight
// to the USB CDC FIFO without MicroPython's console, dupterm or scheduler.
// Nothing waits for the host to read it.
static void __attribute__((noreturn, noinline)) core1_reboot(void) {
    (void)save_and_disable_interrupts();
    watchdog_reboot(0, SRAM_END, REBOOT_DELAY_MS);
    multicore_reset_core1();
    watchdog_reboot(0, SRAM_END, REBOOT_DELAY_MS);
    #if MICROPY_HW_USB_CDC
    static const char msg[] = "ZenibaOS: core 1 did not return to a safepoint; rebooting\r\n";
    if (tud_inited() && tud_cdc_n_connected(0)) {
        tud_cdc_n_write(0, msg, sizeof(msg) - 1);
        tud_cdc_n_write_flush(0);
    }
    #endif
    for (;;) {
        __wfi();
    }
}

static void core1_retire_or_reboot(void) {
    if (!core1_retire_thread()) {
        core1_reboot();
    }
}

// The derivation calls this from main.c at soft_reset_exit, before the
// "MPY: soft reboot" banner, whose output reaches guest dupterm streams.
// From here until zeniba_vm_ready() after the next mp_init(), no thread may
// start.
void zeniba_soft_reset_begin(void) {
    vm_phase = zs_vm_event(vm_phase, ZS_VM_RESET_BEGIN, false);
    core1_retire_or_reboot();
    // Core 1 has stopped. Operations end here, before the banner reaches any
    // guest stream; vm_roots_clear() repeats this without effect.
    zo_shutdown();
}

// Roots and core 1 bookkeeping of a VM, cleared when it ends and again before
// the next one starts. Old-VM Python that runs after mp_thread_deinit() may
// still set them; gc_sweep_all() then frees what they point to.
static void vm_roots_clear(void) {
    initialized = false;
    // Outstanding operations end with the VM. zo_shutdown() makes every
    // handle stale and closes the table before its lock is released, then
    // tells the native cancel hook about each live one, while their
    // callbacks are still rooted below. A completion signalled from here
    // until the next init() is dropped, and old-VM Python that still runs
    // cannot open a new operation. The second call, from zeniba_vm_ready(),
    // finds nothing live, so no handle is cancelled twice.
    zo_shutdown();
    MP_STATE_VM(zeniba_retire_exc) = MP_OBJ_NULL;
    MP_STATE_VM(zeniba_core1_stack) = NULL;
    MP_STATE_VM(zeniba_core1_arg) = NULL;
    core1_thread_fn = NULL;
    core1_thread_arg = NULL;
    for (size_t i = 0; i < ZENIBA_APPS; ++i) {
        MP_STATE_VM(zeniba_registry)[i] = MP_OBJ_NULL;
    }
    for (size_t i = 0; i < SLOTS; ++i) {
        MP_STATE_VM(zeniba_instances)[i] = MP_OBJ_NULL;
        MP_STATE_VM(zeniba_contexts)[i] = MP_OBJ_NULL;
    }
    for (size_t i = 0; i < ZO_SLOTS * ZO_PER_SLOT; ++i) {
        MP_STATE_VM(zeniba_op_callbacks)[i] = MP_OBJ_NULL;
    }
    // Package roots and module caches.
    zl_reset();
}

// main.c calls mp_thread_deinit() during a soft reset, after
// zeniba_soft_reset_begin() and before mp_usbd_deinit() and gc_sweep_all().
// Launches stay closed after it returns.
void __wrap_mp_thread_deinit(void) {
    vm_phase = zs_vm_event(vm_phase, ZS_VM_THREAD_DEINIT, false);
    core1_retire_or_reboot();
    // Core 1 is reusable, so the port's reset under the GC mutex is safe.
    __real_mp_thread_deinit();
    // Core 1 is off and reset. gc_sweep_all() follows and runs every
    // finaliser still pending, so the queue only has to forget them. Old-VM
    // Python that still runs, such as a callback mp_usbd_deinit() dispatches,
    // may collect and queue again. zeniba_vm_ready() forgets those entries.
    fin_queue_clear();
    core1_state = ZS_CORE1_OFF;
    core1_retire = false;
    retire_inject = false;
    vm_roots_clear();
}

// The derivation calls this from main.c right after mp_init(), on cold boot
// and after every soft reset, before any Python of the new VM runs. The old
// heap is swept, mp_init() has emptied the scheduler's Python callback
// queue, and core 1 was reset by mp_thread_deinit() or has never run, so a
// launch from here on starts a thread of this VM only. Launches stay closed
// if core 1 is not reusable.
//
// mp_init() keeps static C nodes on the scheduler list and marks them
// pending, so finalise_node and relay_node can fire at the new VM's first
// pending check. A collection in the old VM's last scheduler pass, during
// mp_usbd_deinit()'s wait, leaves finalise_node queued and queue entries
// that gc_sweep_all() has since finalised and freed, at addresses the new
// VM reuses. Clearing the queue here, before any new-VM code checks for
// pending work, leaves that node only entries of the new heap. relay_node
// does nothing until the new VM's init(), because vm_roots_clear() clears
// `initialized` and init() resets the relay.
void zeniba_vm_ready(void) {
    if (core() != 0) {
        return;
    }
    static bool panic_boot_handled;
    if (!panic_boot_handled) {
        panic_boot_handled = true;
        zeniba_panic_record_t record;
        if (zeniba_panic_report(&record)) {
            mp_printf(&mp_plat_print, "Rust panic on core %u (file %08x, line %u)\n",
                (unsigned)record.core, (unsigned)record.file_id, (unsigned)record.line);
        }
    }
    fin_queue_clear();
    finalise_running = false;
    vm_roots_clear();
    __dmb();
    vm_phase = zs_vm_event(vm_phase, ZS_VM_READY, core1_reusable());
}

// ---- stack instrumentation ----

static uint32_t *stack_pointer(void) {
    uint32_t sp;
    __asm volatile ("mov %0, sp" : "=r" (sp));
    return (uint32_t *)sp;
}

// Fills the unused part of this core's stack below the current frame.
static void paint_stack(uint32_t *lo, uint32_t *top) {
    core_state_t *c = &cores[core()];
    uint32_t *hi = stack_pointer() - 64;
    c->top = top;
    c->paint_lo = lo;
    c->paint_hi = hi;
    for (uint32_t *p = lo; p < hi; ++p) {
        *p = STACK_PAINT;
    }
}

// Deepest use of the painted stack in bytes, measured from its top. Each core
// measures only its own stack.
static uint32_t stack_peak(const core_state_t *c) {
    if (c->paint_lo == NULL) {
        return 0;
    }
    const uint32_t *p = c->paint_lo;
    while (p < c->paint_hi && *p == STACK_PAINT) {
        ++p;
    }
    return (uint32_t)((const uint8_t *)c->top - (const uint8_t *)p);
}

// Telemetry of the calling core and the slot it dispatches. The painted
// stack keeps its deepest mark, so measuring it only now and then loses no
// peak, only reports it later.
static void own_telemetry(telemetry_t *t, bool measure_stack) {
    uint32_t me = core();
    core_state_t *c = &cores[me];
    if (measure_stack) {
        c->peak = stack_peak(c);
    }
    t->slot = slots[me];
    t->stack_size = c->paint_lo ? (uint32_t)((uint8_t *)c->top - (uint8_t *)c->paint_lo) : 0;
    t->stack_peak = c->peak;
    t->stack_base = (uint32_t)(uintptr_t)c->paint_lo;
    t->lock_violations = c->lock_violations;
    t->wrong_core = c->wrong_core;
    t->refused = c->refused;
}

// One walk of the whole allocation table under the GC lock: about 45 ms on
// the badge's 8 MB heap. Kept out of line and out of GCC's cloning (noipa) so
// that the audit finds it by name and can check that only init() and run()
// walk, never stats().
static __attribute__((noipa)) void heap_walk(void *ctx, uint32_t *total, uint32_t *used) {
    (void)ctx;
    gc_info_t info;
    gc_info(&info);
    *total = (uint32_t)info.total;
    *used = (uint32_t)info.used;
}

// ---- protected calls ----

static uint32_t classify(mp_obj_t exc, qstr *type_name) {
    static const struct {
        const mp_obj_type_t *type;
        uint8_t code;
    } classes[] = {
        {&mp_type_MemoryError, ZENIBA_EXC_MEMORY},
        {&mp_type_KeyboardInterrupt, ZENIBA_EXC_KEYBOARD_INTERRUPT},
        {&mp_type_RuntimeError, ZENIBA_EXC_RUNTIME},
        {&mp_type_TypeError, ZENIBA_EXC_TYPE},
        {&mp_type_ValueError, ZENIBA_EXC_VALUE},
        {&mp_type_AttributeError, ZENIBA_EXC_ATTRIBUTE},
        {&mp_type_NameError, ZENIBA_EXC_NAME},
        {&mp_type_ImportError, ZENIBA_EXC_IMPORT},
        {&mp_type_OSError, ZENIBA_EXC_OS},
        {&mp_type_LookupError, ZENIBA_EXC_LOOKUP},
        {&mp_type_ArithmeticError, ZENIBA_EXC_ARITHMETIC},
        {&mp_type_AssertionError, ZENIBA_EXC_ASSERTION},
    };
    const mp_obj_type_t *type = mp_obj_get_type(exc);
    *type_name = (qstr)type->name;
    uint32_t code = ZENIBA_EXC_OTHER;
    for (size_t i = 0; i < MP_ARRAY_SIZE(classes); ++i) {
        if (mp_obj_is_subclass_fast(MP_OBJ_FROM_PTR(type), MP_OBJ_FROM_PTR(classes[i].type))) {
            code = classes[i].code;
            break;
        }
    }
    // The first traceback entry is the innermost frame: (file, line, block).
    size_t n = 0, *values = NULL;
    mp_obj_exception_get_traceback(exc, &n, &values);
    uint32_t line = n >= 3 ? (uint32_t)values[1] : 0;
    return ZENIBA_ERROR(code, line);
}

static void record_error(slot_stats_t *s, zeniba_ack_t *ack, uint32_t detail, qstr type_name) {
    ack->status = ZENIBA_STATUS_RAISED;
    ack->detail = detail;
    s->raised++;
    s->last_error = detail;
    s->last_error_type = type_name;
}

static mp_obj_t *op_callback(uint8_t slot, uint32_t handle) {
    return &MP_STATE_VM(zeniba_op_callbacks)[slot * ZO_PER_SLOT + ZO_HANDLE_INDEX(handle)];
}

// Everything an instance holds, released by its dispatcher between
// callbacks: outstanding operations first, so no completion can be posted
// for them any more and any already queued is dropped at delivery, then the
// operation callbacks, the package context with its module cache, and the
// app and ctx roots. The slot is reused only after the Stop is answered.
static void teardown(uint8_t slot, slot_stats_t *s) {
    // Requests the instance sent are dropped and requests it owes a reply
    // end with PEER_GONE for their clients, before its own handles go.
    zi_stop_slot(slot);
    // A native service learns of each cancelled handle through its hook
    // (zo_set_cancel_hook) and releases its own work.
    uint32_t cancelled = zo_stop_slot(slot);
    if (s != NULL) {
        s->ops_cancelled += cancelled;
    }
    for (size_t i = 0; i < ZO_PER_SLOT; ++i) {
        MP_STATE_VM(zeniba_op_callbacks)[slot * ZO_PER_SLOT + i] = MP_OBJ_NULL;
    }
    zl_teardown(slot);
    MP_STATE_VM(zeniba_instances)[slot] = MP_OBJ_NULL;
    MP_STATE_VM(zeniba_contexts)[slot] = MP_OBJ_NULL;
}

// Runs the Python side of a launch or event. Raises on any guest error.
// `callback` is the operation callback for an operation event.
static mp_obj_t guest_call(const zeniba_command_t *cmd, mp_obj_t callback, uint8_t op_kind) {
    mp_obj_t *instance = &MP_STATE_VM(zeniba_instances)[cmd->slot];
    mp_obj_t *ctx = &MP_STATE_VM(zeniba_contexts)[cmd->slot];
    if (cmd->kind == ZENIBA_COMMAND_LAUNCH) {
        mp_obj_t app = MP_STATE_VM(zeniba_registry)[cmd->arg - 1];
        mp_obj_t ctx_items[2] = {MP_OBJ_NEW_SMALL_INT(cmd->slot), mp_obj_new_int_from_uint(cmd->generation)};
        *ctx = mp_obj_new_tuple(2, ctx_items);
        if (mp_obj_is_type(app, &mp_type_tuple)) {
            // A package: a fresh context, then its entry module is the app.
            // Its start() and its on_event(), if any, are module-level
            // functions.
            size_t n;
            mp_obj_t *items;
            mp_obj_tuple_get(app, &n, &items);
            zl_context_new(cmd->slot, items[0]);
            *instance = zl_load_entry(cmd->slot, items[1]);
        } else {
            *instance = mp_call_function_0(app);
        }
        mp_obj_t start[3];
        mp_load_method(*instance, MP_QSTR_start, start);
        start[2] = *ctx;
        return mp_call_method_n_kw(1, 0, start);
    }
    if (callback != MP_OBJ_NULL && (op_kind == ZO_KIND_IPC_REQUEST || op_kind == ZO_KIND_IPC_SERVICE)) {
        return zi_deliver(op_kind, cmd->slot, cmd->generation, cmd->arg, callback, *ctx);
    }
    if (callback != MP_OBJ_NULL) {
        mp_obj_t args[2] = {*ctx, mp_obj_new_int_from_uint(cmd->arg)};
        return mp_call_function_n_kw(callback, 2, 0, args);
    }
    return zl_call_event(*instance, *ctx, cmd->event_kind, cmd->arg);
}

// Executes one command on the calling core and fills in its acknowledgement.
// The command's slot must belong to this core. Only that core writes the
// slot's statistics.
static void dispatch(const zeniba_command_t *cmd, zeniba_ack_t *ack) {
    slot_stats_t *s = &slots[cmd->slot];
    core_state_t *c = &cores[core()];
    ack->kind = cmd->kind;
    ack->slot = cmd->slot;
    ack->status = ZENIBA_STATUS_CONTINUE;
    ack->reserved = 0;
    ack->generation = cmd->generation;
    ack->seq = cmd->seq;
    ack->detail = 0;

    bool own_slot = core() == cmd->slot;
    if (!own_slot) {
        c->wrong_core++;
    }
    if (cmd->kind == ZENIBA_COMMAND_STOP) {
        // Release everything the instance holds. A Stop is always answered
        // with Continue, so it runs here even on the wrong core, which the
        // counter above reports.
        teardown(cmd->slot, own_slot ? s : NULL);
        if (own_slot) {
            s->generation = 0;
            s->stops++;
        }
        return;
    }
    if (!own_slot) {
        ack->status = ZENIBA_STATUS_RAISED;
        ack->detail = ZENIBA_ERROR(ZENIBA_EXC_WRONG_CORE, core());
        return;
    }

    if (cmd->kind == ZENIBA_COMMAND_LAUNCH) {
        s->launches++;
        s->generation = cmd->generation;
        if (cmd->arg == 0 || cmd->arg > ZENIBA_APPS || MP_STATE_VM(zeniba_registry)[cmd->arg - 1] == MP_OBJ_NULL) {
            record_error(s, ack, ZENIBA_ERROR(ZENIBA_EXC_NO_APP, cmd->arg), MP_QSTRnull);
            return;
        }
        // The previous instance's Stop left nothing behind. Anything still
        // here is released now and shows up in ops_cancelled.
        if (zo_count(cmd->slot) != 0 || zl_context_active(cmd->slot)) {
            teardown(cmd->slot, s);
        }
    } else {
        s->events++;
        if (s->generation != cmd->generation || MP_STATE_VM(zeniba_instances)[cmd->slot] == MP_OBJ_NULL) {
            record_error(s, ack, ZENIBA_ERROR(ZENIBA_EXC_NO_CONTEXT, 0), MP_QSTRnull);
            return;
        }
    }
    mp_obj_t callback = MP_OBJ_NULL;
    uint8_t op_kind = 0;
    if (cmd->kind == ZENIBA_COMMAND_EVENT && cmd->event_kind == ZENIBA_EVENT_OPERATION) {
        // A completion runs guest code only if the operation is still live
        // for this instance. A cancelled operation, a completion queued
        // before a cancel, or a handle from an earlier instance is dropped
        // here without calling Python.
        if (zo_deliver(cmd->arg, cmd->slot, cmd->generation, time_us_32(), &op_kind) != ZO_OK) {
            s->ops_stale++;
            return;
        }
        mp_obj_t *slot_cb = op_callback(cmd->slot, cmd->arg);
        callback = *slot_cb;
        if (!zo_live(cmd->arg, cmd->slot, cmd->generation)) {
            // A one-shot timer: its entry is free again.
            *slot_cb = MP_OBJ_NULL;
        }
        if (callback == MP_OBJ_NULL) {
            s->ops_stale++;
            return;
        }
    }
    if (c->locks_held != 0) {
        c->lock_violations++;
        record_error(s, ack, ZENIBA_ERROR(ZENIBA_EXC_LOCK_HELD, c->locks_held), MP_QSTRnull);
        return;
    }

    // Bind the instance to this thread for the duration of the callback.
    c->slot = cmd->slot;
    c->generation = cmd->generation;
    uint32_t began = time_us_32();
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t result = guest_call(cmd, callback, op_kind);
        nlr_pop();
        if (result == MP_OBJ_FROM_PTR(&exit_obj)) {
            ack->status = ZENIBA_STATUS_EXIT;
            s->exits++;
        }
    } else {
        mp_obj_t exc = MP_OBJ_FROM_PTR(nlr.ret_val);
        if (mp_obj_is_subclass_fast(MP_OBJ_FROM_PTR(mp_obj_get_type(exc)), MP_OBJ_FROM_PTR(&mp_type_SystemExit))) {
            ack->status = ZENIBA_STATUS_EXIT;
            s->exits++;
        } else {
            qstr type_name;
            uint32_t detail = classify(exc, &type_name);
            record_error(s, ack, detail, type_name);
            if (ZENIBA_ERROR_CLASS(detail) == ZENIBA_EXC_KEYBOARD_INTERRUPT && core() == 0) {
                // Ctrl-C on the console. Stop this instance, then leave run().
                interrupt_pending = true;
            }
        }
    }
    uint32_t took = time_us_32() - began;
    if (took > s->max_callback_us) {
        s->max_callback_us = took;
    }
    c->generation = 0;
}

// ---- relay port ----

uint32_t zr_port_lock(void) {
    return lock_box();
}

void zr_port_unlock(uint32_t state) {
    unlock_box(state);
}

uint32_t zr_port_now_us(void) {
    return time_us_32();
}

void zr_port_dispatch_foreground(const zeniba_command_t *cmd, zeniba_ack_t *ack) {
    dispatch(cmd, ack);
}

void zr_port_wake_worker(void) {
    __sev();
}

void zr_port_idle(void) {
    tight_loop_contents();
}

// Outside run() the core 0 scheduler finishes a late Stop drain. It runs
// whenever system code is between bytecodes or waits, for example in
// time.sleep_ms() or the REPL.
static void relay_node_cb(mp_sched_node_t *node) {
    (void)node;
    if (core() == 0 && initialized && !in_loop) {
        zr_background();
    }
}

void zr_port_kick(void) {
    mp_sched_schedule_node(&relay_node, relay_node_cb);
}

// ---- core 0 loop ----

static void require_core0(void) {
    if (core() != 0) {
        cores[core()].refused++;
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("core 0 only"));
    }
}

static void require_ready(void) {
    require_core0();
    if (!initialized) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("call init() first"));
    }
}

// The requester for supervisor calls made from Python on core 0: the bound
// foreground instance inside a callback, otherwise the system.
static void requester(uint8_t *slot, uint32_t *generation) {
    if (cores[0].generation != 0) {
        *slot = cores[0].slot;
        *generation = cores[0].generation;
    } else {
        *slot = ZENIBA_REQUESTER_SYSTEM;
        *generation = 0;
    }
}

// ---- Python bindings ----

static mp_obj_t zeniba_init(void) {
    require_core0();
    if (in_loop) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("run() is active"));
    }
    // Reinitializing under a live core 1 thread would pull its state away
    // mid-callback.
    if (!core1_reusable()) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("core 1 is running; soft reset first"));
    }
    if (box_lock == NULL) {
        box_lock = spin_lock_instance((uint)spin_lock_claim_unused(true));
    }
    park_setup();
    gc_lock_mutex();
    memset(gc_stats, 0, sizeof(gc_stats));
    memset(&fin_stats, 0, sizeof(fin_stats));
    gc_irq_refused[0] = gc_irq_refused[1] = 0;
    gc_unlock_mutex();

    zeniba_sv_reset();
    zr_reset();
    memset(slots, 0, sizeof(slots));
    memset(&worker_telemetry, 0, sizeof(worker_telemetry));
    for (size_t i = 0; i < ZENIBA_APPS; ++i) {
        MP_STATE_VM(zeniba_registry)[i] = MP_OBJ_NULL;
    }
    for (size_t i = 0; i < SLOTS; ++i) {
        MP_STATE_VM(zeniba_instances)[i] = MP_OBJ_NULL;
        MP_STATE_VM(zeniba_contexts)[i] = MP_OBJ_NULL;
    }
    // Anything still live, from an init() without a soft reset in between,
    // reaches the cancel hook before its callback is unrooted. Then the
    // table opens.
    zo_reset();
    for (size_t i = 0; i < ZO_SLOTS * ZO_PER_SLOT; ++i) {
        MP_STATE_VM(zeniba_op_callbacks)[i] = MP_OBJ_NULL;
    }
    if (!files_mutex_ready) {
        mp_thread_mutex_init(&files_mutex);
        files_mutex_ready = true;
    }
    zl_reset();
    zi_reset();
    memset(cores, 0, sizeof(cores));
    cores[0].thread = mp_thread_get_state();
    registry_frozen = false;
    interrupt_pending = false;
    paint_stack((uint32_t *)&__StackBottom, (uint32_t *)&__StackTop);
    zh_reset(&heap_sample, time_us_32(), heap_walk, NULL);
    initialized = true;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_init_obj, zeniba_init);

// Registration closes when run() first starts. Core 1 reads the registry only
// for a Launch that run() hands it through the mailbox, and the mailbox spin
// lock orders the registry writes before that read.
static mp_obj_t zeniba_register(mp_obj_t app_in, mp_obj_t factory) {
    require_ready();
    if (registry_frozen) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("register before run()"));
    }
    mp_int_t app = mp_obj_get_int(app_in);
    if (app < 1 || app > ZENIBA_APPS || !mp_obj_is_callable(factory)) {
        mp_raise_ValueError(MP_ERROR_TEXT("app 1..8 and a callable"));
    }
    MP_STATE_VM(zeniba_registry)[app - 1] = factory;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zeniba_register_obj, zeniba_register);

// register_package(app, root, entry): launching `app` creates a new context
// for the instance with package root `root` and runs `entry` ("main.py")
// from it. The launch checks both; see zeniba_loader.h.
//
// Before the first run() any caller may register. After it (U01), only
// system code on core 0 between run() calls may, and only while the
// supervisor reports no launch pending: no foreground is queued and every
// occupant's Launch has been acknowledged. A dispatcher reads the registry
// only while running a Launch, so nothing reads the entry being replaced,
// and the next Launch reaches core 1 through the mailbox spin lock, which
// orders this write before that read. Instances already running keep the
// package they were launched with. A pending launch raises OSError(EBUSY);
// pump run() and register again.
static mp_obj_t zeniba_register_package(mp_obj_t app_in, mp_obj_t root, mp_obj_t entry) {
    require_ready();
    if (registry_frozen) {
        if (core() != 0 || in_loop || cores[0].generation != 0) {
            mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("register after run(): system code only"));
        }
        if (zeniba_sv_launch_pending()) {
            mp_raise_OSError(MP_EBUSY);
        }
    }
    mp_int_t app = mp_obj_get_int(app_in);
    if (app < 1 || app > ZENIBA_APPS || !mp_obj_is_str(root) || !mp_obj_is_str(entry)) {
        mp_raise_ValueError(MP_ERROR_TEXT("app 1..8, root and entry"));
    }
    mp_obj_t items[2] = {root, entry};
    MP_STATE_VM(zeniba_registry)[app - 1] = mp_obj_new_tuple(2, items);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(zeniba_register_package_obj, zeniba_register_package);

// Copies core 1's telemetry where stats() reads it. Called on core 1 only.
static void publish_worker_telemetry(bool measure_stack) {
    telemetry_t t;
    own_telemetry(&t, measure_stack);
    uint32_t irq = lock_box();
    worker_telemetry = t;
    unlock_box(irq);
}

// Persistent worker dispatcher. Start it once per boot with
// _thread.start_new_thread(_zeniba.worker_loop, ()). It returns only when a
// soft reset retires core 1.
static mp_obj_t zeniba_worker_loop(void) {
    if (core() != 1) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("worker loop belongs on core 1"));
    }
    if (!initialized || zr_worker_ready()) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("init() first, once per boot"));
    }
    core_state_t *c = &cores[1];
    c->generation = 0;
    c->locks_held = 0;
    c->thread = mp_thread_get_state();
    // modthread placed the thread state near the top of this stack and set
    // stack_limit to the usable size below it.
    char *top = MP_STATE_THREAD(stack_top);
    char *lo = top - MP_STATE_THREAD(stack_limit);
    // Never below the allocation, whatever limit the thread was given.
    char *base = MP_STATE_VM(zeniba_core1_stack);
    if (lo < base) {
        lo = base;
    }
    paint_stack((uint32_t *)(((uintptr_t)lo + 3u) & ~(uintptr_t)3u), (uint32_t *)top);
    publish_worker_telemetry(true);
    zr_set_worker_ready(true);
    for (uint32_t dispatched = 0; !core1_retire;) {
        zeniba_command_t cmd;
        if (!zr_worker_take(&cmd)) {
            // A soft reset sets core1_retire and then signals an event.
            __wfe();
            continue;
        }
        zeniba_ack_t ack;
        dispatch(&cmd, &ack);
        // The stack scan reads up to 16 KiB of PSRAM, so not every time.
        publish_worker_telemetry(dispatched % 16 == 0);
        zr_worker_post(&ack);
        __sev();
        ++dispatched;
    }
    zr_set_worker_ready(false);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_worker_loop_obj, zeniba_worker_loop);

static mp_obj_t zeniba_worker_is_ready(void) {
    return mp_obj_new_bool(zr_worker_ready());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_worker_ready_obj, zeniba_worker_is_ready);

// Posts the completions of ready operations as events, per slot. A refused
// post (full queue, instance stopping) leaves the operation ready for the
// next pass and moves on to the other slot. Returns whether it posted any.
static bool post_operations(void) {
    bool posted = false;
    uint32_t now = time_us_32();
    for (uint8_t slot = 0; slot < SLOTS; ++slot) {
        uint32_t generation, handle;
        while (zo_next_ready(slot, now, &generation, &handle)) {
            if (zeniba_sv_post_event(slot, generation, ZENIBA_EVENT_OPERATION, handle) != ZENIBA_OK) {
                zo_unpost(handle);
                break;
            }
            posted = true;
        }
    }
    return posted;
}

// Persistent foreground dispatcher: runs for `ms` milliseconds, then returns
// to the caller (the system code standing in for the shell). An exception
// that ends it, Ctrl-C included, leaves only after zr_drain_stops().
static mp_obj_t zeniba_run(mp_obj_t ms_in) {
    require_ready();
    if (in_loop) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("run() is not reentrant"));
    }
    uint32_t ms = (uint32_t)mp_obj_get_int(ms_in);
    uint32_t began = mp_hal_ticks_ms();
    registry_frozen = true;
    in_loop = true;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        for (;;) {
            bool moved = zr_service_worker(false);
            moved |= zr_service_foreground();
            zi_poll();
            moved |= post_operations();
            zr_drain_notices();
            zr_background();
            finalise_pending();
            zh_poll(&heap_sample, time_us_32(), heap_walk, NULL);
            if (interrupt_pending) {
                interrupt_pending = false;
                mp_raise_type(&mp_type_KeyboardInterrupt);
            }
            if (mp_hal_ticks_ms() - began >= ms) {
                break;
            }
            if (!moved) {
                // Runs scheduled callbacks and raises a pending Ctrl-C.
                mp_event_wait_ms(1);
            }
        }
        nlr_pop();
    } else {
        zr_drain_stops();
        in_loop = false;
        nlr_jump(nlr.ret_val);
    }
    in_loop = false;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_run_obj, zeniba_run);

static mp_obj_t zeniba_launch_foreground(mp_obj_t app_in) {
    require_ready();
    if (cores[0].generation != 0) {
        return MP_OBJ_NEW_SMALL_INT(ZENIBA_ERR_DENIED);
    }
    uint32_t generation = 0;
    int32_t rc = zeniba_sv_launch_foreground((uint32_t)mp_obj_get_int(app_in), &generation);
    return rc == ZENIBA_OK ? mp_obj_new_int_from_uint(generation) : MP_OBJ_NEW_SMALL_INT(0);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_launch_foreground_obj, zeniba_launch_foreground);

static mp_obj_t zeniba_spawn_worker(mp_obj_t app_in) {
    require_ready();
    uint8_t slot;
    uint32_t requester_generation, generation = 0;
    requester(&slot, &requester_generation);
    int32_t rc = zeniba_sv_spawn_worker(slot, requester_generation, (uint32_t)mp_obj_get_int(app_in), &generation);
    return rc == ZENIBA_OK ? mp_obj_new_int_from_uint(generation) : MP_OBJ_NEW_SMALL_INT(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_spawn_worker_obj, zeniba_spawn_worker);

static mp_obj_t zeniba_stop(mp_obj_t slot_in, mp_obj_t generation_in) {
    require_ready();
    uint8_t slot;
    uint32_t requester_generation;
    requester(&slot, &requester_generation);
    int32_t rc = zeniba_sv_stop(slot, requester_generation, (uint8_t)mp_obj_get_int(slot_in), mp_obj_get_int_truncated(generation_in));
    return MP_OBJ_NEW_SMALL_INT(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_2(zeniba_stop_obj, zeniba_stop);

static mp_obj_t zeniba_post(size_t n_args, const mp_obj_t *args) {
    require_ready();
    mp_int_t kind = mp_obj_get_int(args[2]);
    if (kind < 0 || kind >= (mp_int_t)ZENIBA_EVENT_ADAPTER_FIRST) {
        // Adapter event kinds carry operation handles; only the adapter
        // posts them.
        mp_raise_ValueError(MP_ERROR_TEXT("event kind 0..0x7fff"));
    }
    int32_t rc = zeniba_sv_post_event((uint8_t)mp_obj_get_int(args[0]), mp_obj_get_int_truncated(args[1]),
        (uint16_t)kind, mp_obj_get_int_truncated(args[3]));
    return MP_OBJ_NEW_SMALL_INT(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zeniba_post_obj, 4, 4, zeniba_post);

static mp_obj_t zeniba_occupant(mp_obj_t slot_in) {
    require_ready();
    return mp_obj_new_int_from_uint(zeniba_sv_occupant((uint8_t)mp_obj_get_int(slot_in)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_occupant_obj, zeniba_occupant);

// ZENIBA_PHASE_* of the slot: 0 free, 1 starting, 2 running, 3 held,
// 4 stopping.
static mp_obj_t zeniba_phase(mp_obj_t slot_in) {
    require_ready();
    return MP_OBJ_NEW_SMALL_INT(zeniba_sv_phase((uint8_t)mp_obj_get_int(slot_in)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_phase_obj, zeniba_phase);

// owner(slot) -> int. Generation of the foreground that owns the slot's
// occupant, or 0 when the slot is free or its occupant is independent. A
// query, like occupant(): any caller on core 0.
static mp_obj_t zeniba_owner(mp_obj_t slot_in) {
    require_ready();
    return mp_obj_new_int_from_uint(zeniba_sv_owner((uint8_t)mp_obj_get_int(slot_in)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_owner_obj, zeniba_owner);

// queued(slot) -> int. Events queued for the slot's occupant and not yet
// dispatched (a held foreground's wait here), 0 when the slot is free, or
// ZENIBA_ERR_ARGUMENT. Any caller on core 0.
static mp_obj_t zeniba_queued(mp_obj_t slot_in) {
    require_ready();
    return MP_OBJ_NEW_SMALL_INT(zeniba_sv_queued((uint8_t)mp_obj_get_int(slot_in)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_queued_obj, zeniba_queued);

// Home belongs to system code, which reads the buttons. A guest callback
// on core 0 cannot press, take or resume it.
static void require_system(void) {
    require_ready();
    if (cores[0].generation != 0) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("system code only"));
    }
}

// press_home(). Latches a Home press in the supervisor (P08). It takes
// effect once the foreground has no callback outstanding; a full event
// queue cannot discard it, and repeated presses before then make one request.
static mp_obj_t zeniba_press_home(void) {
    require_system();
    zeniba_sv_press_home();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_press_home_obj, zeniba_press_home);

// take_home() -> int or None. Once a Home press has taken effect, the
// generation of the foreground it holds (0 if none was live), reported once.
// The held foreground receives no events until system code replaces or
// stops it.
static mp_obj_t zeniba_take_home(void) {
    require_system();
    uint32_t generation = 0;
    if (zeniba_sv_take_home(&generation) != 1) {
        return mp_const_none;
    }
    return mp_obj_new_int_from_uint(generation);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_take_home_obj, zeniba_take_home);

// resume() -> bool. Clears a Home hold: the held foreground receives its
// queued events again (pause on Home). False when no live foreground is
// there to resume. System code only, like press_home().
static mp_obj_t zeniba_resume(void) {
    require_system();
    return mp_obj_new_bool(zeniba_sv_resume_foreground() != 0);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_resume_obj, zeniba_resume);

// Returns and clears queued notices as (kind, slot, generation, reason, detail).
static mp_obj_t zeniba_notices(void) {
    require_ready();
    zr_drain_notices();
    mp_obj_t list = mp_obj_new_list(0, NULL);
    zeniba_notice_t n;
    while (zr_take_notice(&n)) {
        mp_obj_t items[5] = {
            MP_OBJ_NEW_SMALL_INT(n.kind), MP_OBJ_NEW_SMALL_INT(n.slot),
            mp_obj_new_int_from_uint(n.generation), MP_OBJ_NEW_SMALL_INT(n.reason),
            mp_obj_new_int_from_uint(n.detail),
        };
        mp_obj_list_append(list, mp_obj_new_tuple(5, items));
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_notices_obj, zeniba_notices);

// Whether each slot still holds roots: (foreground, worker). The app and ctx
// objects, a package context and any operation callback count.
static mp_obj_t zeniba_roots(void) {
    require_ready();
    mp_obj_t items[SLOTS];
    for (size_t i = 0; i < SLOTS; ++i) {
        bool held = MP_STATE_VM(zeniba_instances)[i] != MP_OBJ_NULL
            || MP_STATE_VM(zeniba_contexts)[i] != MP_OBJ_NULL
            || zl_context_active((uint8_t)i);
        for (size_t j = 0; j < ZO_PER_SLOT; ++j) {
            held |= MP_STATE_VM(zeniba_op_callbacks)[i * ZO_PER_SLOT + j] != MP_OBJ_NULL;
        }
        items[i] = mp_obj_new_bool(held);
    }
    return mp_obj_new_tuple(SLOTS, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_roots_obj, zeniba_roots);

// ---- per-instance bindings (task P05) ----
//
// Guests call these from their own callbacks, on either core. They act on
// the instance bound to the calling thread and never reach Rust.

static void bound_instance(uint8_t *slot, uint32_t *generation) {
    const core_state_t *c = &cores[core()];
    if (c->generation == 0 || c->thread != mp_thread_get_state()) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("no instance on this thread"));
    }
    *slot = c->slot;
    *generation = c->generation;
}

// Longest timer delay or period. Due times are compared as signed 32-bit
// microsecond differences.
#define OP_MAX_MS 2000000

static uint32_t delay_arg(mp_obj_t ms_in, bool allow_zero) {
    mp_int_t ms = mp_obj_get_int(ms_in);
    if (ms < (allow_zero ? 0 : 1) || ms > OP_MAX_MS) {
        mp_raise_ValueError(MP_ERROR_TEXT("delay out of range"));
    }
    return (uint32_t)ms * 1000u;
}

// zeniba_op_open.h has the sequence and why its order matters.
static mp_obj_t open_operation(uint8_t kind, mp_obj_t callback, uint32_t delay_us, uint32_t period_us) {
    uint8_t slot;
    uint32_t generation;
    bound_instance(&slot, &generation);
    return zr_open_operation(slot, generation, kind, callback,
        &MP_STATE_VM(zeniba_op_callbacks)[slot * ZO_PER_SLOT], zr_port_now_us, delay_us, period_us);
}

// The IPC binding (zeniba_ipc_py.c) acts on the same bound instance and
// roots its callbacks with the operation callbacks.
void zi_port_bound(uint8_t *slot, uint32_t *generation) {
    bound_instance(slot, generation);
}

mp_obj_t *zi_port_roots(uint8_t slot) {
    return &MP_STATE_VM(zeniba_op_callbacks)[slot * ZO_PER_SLOT];
}

#ifdef ZNET_WITH_PORTAL
// The portal binding runs its service calls (N77 lwIP endpoints, DHCP DNS
// advertisement and endpoint reservations) on core 0 only. It enforces this
// instead of marshalling a synchronous guest call across cores.
bool zi_port_core0(void) {
    return core() == 0;
}
#endif

// Also read with the IPC table's spin lock held: one load of the timer
// register, no lock and no allocation.
uint32_t zi_port_now_us(void) {
    return time_us_32();
}

// after(ms, callback[, period_ms]) -> handle. Calls callback(ctx, handle)
// from this instance's dispatcher once `ms` have passed, then every
// `period_ms` if given. Ticks that the dispatcher could not deliver in time
// merge into one. The timer ends with the instance.
static mp_obj_t zeniba_after(size_t n_args, const mp_obj_t *args) {
    uint32_t delay = delay_arg(args[0], true);
    uint32_t period = n_args > 2 && args[2] != mp_const_none ? delay_arg(args[2], false) : 0;
    return open_operation(ZO_KIND_TIMER, args[1], delay, period);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(zeniba_after_obj, 2, 3, zeniba_after);

// listen(callback) -> handle. Calls callback(ctx, handle) each time a native
// service or system code completes the handle with signal(). Completions
// that arrive before delivery merge into one.
static mp_obj_t zeniba_listen(mp_obj_t callback) {
    return open_operation(ZO_KIND_NATIVE, callback, 0, 0);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_listen_obj, zeniba_listen);

// cancel(handle) -> bool. Ends one of this instance's operations. A
// completion already queued for it is dropped. False if it had already
// ended or belongs to another instance.
static mp_obj_t zeniba_cancel(mp_obj_t handle_in) {
    uint8_t slot;
    uint32_t generation;
    bound_instance(&slot, &generation);
    uint32_t handle = (uint32_t)mp_obj_get_int_truncated(handle_in);
    if (zo_close(handle, slot, generation) != ZO_OK) {
        return mp_const_false;
    }
    *op_callback(slot, handle) = MP_OBJ_NULL;
    return mp_const_true;
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_cancel_obj, zeniba_cancel);

// read(name) -> bytes. A file of this instance's package, at most 64 KiB.
static mp_obj_t zeniba_read(mp_obj_t name) {
    uint8_t slot;
    uint32_t generation;
    bound_instance(&slot, &generation);
    return zl_read(slot, name);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_read_obj, zeniba_read);

// path(name) -> str. The absolute path of a file of this instance's package.
static mp_obj_t zeniba_path(mp_obj_t name) {
    uint8_t slot;
    uint32_t generation;
    bound_instance(&slot, &generation);
    return zl_resolve(slot, name);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_path_obj, zeniba_path);

// System side, core 0.

// signal(handle) -> bool. Completes a listen() handle. False if the handle
// is no longer live: the completion is dropped and counted.
static mp_obj_t zeniba_signal(mp_obj_t handle_in) {
    require_ready();
    return mp_obj_new_bool(zo_signal((uint32_t)mp_obj_get_int_truncated(handle_in)) == ZO_OK);
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_signal_obj, zeniba_signal);

// modules(slot) -> dict or None. The instance's private module cache, for
// inspection from system code.
static mp_obj_t zeniba_modules(mp_obj_t slot_in) {
    require_ready();
    return zl_modules((uint8_t)mp_obj_get_int(slot_in));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_modules_obj, zeniba_modules);

// operations(slot) -> int. Live operations of the slot's instance.
static mp_obj_t zeniba_operations(mp_obj_t slot_in) {
    require_ready();
    return MP_OBJ_NEW_SMALL_INT(zo_count((uint8_t)mp_obj_get_int(slot_in)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(zeniba_operations_obj, zeniba_operations);

// The instance bound to the calling thread as (slot, generation), or None.
static mp_obj_t zeniba_current(void) {
    const core_state_t *c = &cores[core()];
    uint32_t generation = c->generation;
    if (generation == 0 || c->thread != mp_thread_get_state()) {
        return mp_const_none;
    }
    mp_obj_t items[2] = {MP_OBJ_NEW_SMALL_INT(c->slot), mp_obj_new_int_from_uint(generation)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_current_obj, zeniba_current);

static mp_obj_t zeniba_core(void) {
    return MP_OBJ_NEW_SMALL_INT(core());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_core_obj, zeniba_core);

// True only while a collector has the world stopped. Safe in a hard IRQ: it
// allocates nothing. A handler that ever sees True ran inside a collection.
static mp_obj_t zeniba_world_stopped(void) {
    return mp_obj_new_bool(world_stopped);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_world_stopped_obj, zeniba_world_stopped);

// ZS_CORE1_*: 0 off, 1 starting, 2 running. Off is reported from the moment
// core 1 publishes it. retire_core1() and start_new_thread() also wait for
// core 1 to finish its departure.
static mp_obj_t zeniba_core1_state(void) {
    return MP_OBJ_NEW_SMALL_INT(core1_state);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_core1_state_obj, zeniba_core1_state);

// Whether core 1 has finished its departure (zs_core1_reusable()): off, and
// core1_entry clear. Allocates nothing.
static mp_obj_t zeniba_core1_reusable(void) {
    return mp_obj_new_bool(core1_reusable());
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_core1_reusable_obj, zeniba_core1_reusable);

// Runs the soft reset's retirement of core 1 without the reset. Returns the
// milliseconds it took, or -1 if core 1 did not return in time.
static mp_obj_t zeniba_retire_core1(void) {
    require_core0();
    if (in_loop) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("run() is active"));
    }
    uint32_t began = mp_hal_ticks_ms();
    bool ok = core1_retire_thread();
    core1_retire = false;
    return MP_OBJ_NEW_SMALL_INT(ok ? (mp_int_t)(mp_hal_ticks_ms() - began) : -1);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_retire_core1_obj, zeniba_retire_core1);

static mp_obj_t pair(uint32_t a, uint32_t b) {
    mp_obj_t items[2] = {mp_obj_new_int_from_uint(a), mp_obj_new_int_from_uint(b)};
    return mp_obj_new_tuple(2, items);
}

static mp_obj_t triple(uint32_t a, uint32_t b, uint32_t c) {
    mp_obj_t items[3] = {mp_obj_new_int_from_uint(a), mp_obj_new_int_from_uint(b), mp_obj_new_int_from_uint(c)};
    return mp_obj_new_tuple(3, items);
}

static void put(mp_obj_t dict, qstr key, mp_obj_t value) {
    mp_obj_dict_store(dict, MP_OBJ_NEW_QSTR(key), value);
}

static mp_obj_t zeniba_stats(void) {
    require_ready();
    // The last sample that init() or run() took. stats() does not walk.
    zh_heap_t h = zh_last(&heap_sample);
    // Snapshots first, then the allocations that build the dict.
    telemetry_t f, w;
    own_telemetry(&f, true);
    uint32_t irq = lock_box();
    w = worker_telemetry;
    unlock_box(irq);
    zr_stats_t r = *zr_stats();
    gc_stats_t g[2];
    fin_stats_t fin;
    gc_lock_mutex();
    memcpy(g, gc_stats, sizeof(g));
    fin = fin_stats;
    uint32_t pending = fin_count;
    gc_unlock_mutex();

    mp_obj_t d = mp_obj_new_dict(0);
    put(d, MP_QSTR_launches, pair(f.slot.launches, w.slot.launches));
    put(d, MP_QSTR_events, pair(f.slot.events, w.slot.events));
    put(d, MP_QSTR_stops, pair(f.slot.stops, w.slot.stops));
    put(d, MP_QSTR_raised, pair(f.slot.raised, w.slot.raised));
    put(d, MP_QSTR_exits, pair(f.slot.exits, w.slot.exits));
    put(d, MP_QSTR_max_callback_us, pair(f.slot.max_callback_us, w.slot.max_callback_us));
    put(d, MP_QSTR_last_error, pair(f.slot.last_error, w.slot.last_error));
    mp_obj_t types[2] = {
        f.slot.last_error_type ? MP_OBJ_NEW_QSTR(f.slot.last_error_type) : mp_const_none,
        w.slot.last_error_type ? MP_OBJ_NEW_QSTR(w.slot.last_error_type) : mp_const_none,
    };
    put(d, MP_QSTR_last_error_type, mp_obj_new_tuple(2, types));
    put(d, MP_QSTR_stack_size, pair(f.stack_size, w.stack_size));
    put(d, MP_QSTR_stack_peak, pair(f.stack_peak, w.stack_peak));
    put(d, MP_QSTR_stack_core1_base, mp_obj_new_int_from_uint(w.stack_base));
    put(d, MP_QSTR_heap_total, mp_obj_new_int_from_uint(h.total));
    put(d, MP_QSTR_heap_used, mp_obj_new_int_from_uint(h.used));
    put(d, MP_QSTR_heap_peak_used, mp_obj_new_int_from_uint(h.peak));
    put(d, MP_QSTR_acks_rejected, pair(r.acks_rejected, r.last_ack_error));
    put(d, MP_QSTR_lock_violations, pair(f.lock_violations, w.lock_violations));
    put(d, MP_QSTR_wrong_core, pair(f.wrong_core, w.wrong_core));
    put(d, MP_QSTR_core1_refused, mp_obj_new_int_from_uint(w.refused));
    put(d, MP_QSTR_notices_dropped, pair(r.notices_dropped, zeniba_sv_notices_dropped()));
    // Exceptional exits from run() with Stops to answer, those that ran out
    // of time, and those the background finished.
    put(d, MP_QSTR_drains, triple(r.drains, r.drains_late, r.drains_completed));
    // GC counters per collecting core, as (core 0, core 1).
    put(d, MP_QSTR_gc_parked, pair(g[0].parked, g[1].parked));
    put(d, MP_QSTR_gc_parked_busy, pair(g[0].parked_busy, g[1].parked_busy));
    put(d, MP_QSTR_gc_alone, pair(g[0].alone, g[1].alone));
    put(d, MP_QSTR_gc_refused, pair(g[0].refused, g[1].refused));
    put(d, MP_QSTR_gc_timed_out, pair(g[0].timed_out, g[1].timed_out));
    put(d, MP_QSTR_gc_nested, pair(g[0].nested, g[1].nested));
    put(d, MP_QSTR_gc_irq_refused, pair(gc_irq_refused[0], gc_irq_refused[1]));
    put(d, MP_QSTR_gc_max_us, pair(g[0].max_us, g[1].max_us));
    put(d, MP_QSTR_gc_park_max_us, pair(g[0].park_max_us, g[1].park_max_us));
    put(d, MP_QSTR_gc_stopped_max_us, pair(g[0].stopped_max_us, g[1].stopped_max_us));
    put(d, MP_QSTR_gc_mark_overflows, pair(g[0].mark_overflows, g[1].mark_overflows));
    // Finalisers: queued, run, still pending, kept for a later collection,
    // forgotten because freed explicitly, skipped as no longer valid, and
    // deferred because a foreground callback was running.
    mp_obj_t fins[7] = {
        mp_obj_new_int_from_uint(fin.queued), mp_obj_new_int_from_uint(fin.run),
        mp_obj_new_int_from_uint(pending), mp_obj_new_int_from_uint(fin.retained),
        mp_obj_new_int_from_uint(fin.forgotten), mp_obj_new_int_from_uint(fin.skipped),
        mp_obj_new_int_from_uint(fin.deferred),
    };
    put(d, MP_QSTR_finalisers, mp_obj_new_tuple(7, fins));
    // Core 1 threads since boot: launched, retired, start timeouts.
    put(d, MP_QSTR_core1, triple(core1_launches, core1_retires, core1_start_timeouts));
    // Operations a Stop cancelled and completions dropped as stale, per slot.
    put(d, MP_QSTR_ops_cancelled, pair(f.slot.ops_cancelled, w.slot.ops_cancelled));
    put(d, MP_QSTR_ops_stale, pair(f.slot.ops_stale, w.slot.ops_stale));
    // The operation table: opened, closed, cancelled, posted, delivered,
    // stale deliveries, stale signals, refused because full, coalesced ticks.
    zo_stats_t o = zo_stats();
    mp_obj_t ops[9] = {
        mp_obj_new_int_from_uint(o.opened), mp_obj_new_int_from_uint(o.closed),
        mp_obj_new_int_from_uint(o.cancelled), mp_obj_new_int_from_uint(o.posted),
        mp_obj_new_int_from_uint(o.delivered), mp_obj_new_int_from_uint(o.stale),
        mp_obj_new_int_from_uint(o.signals_stale), mp_obj_new_int_from_uint(o.full),
        mp_obj_new_int_from_uint(o.coalesced),
    };
    put(d, MP_QSTR_ops, mp_obj_new_tuple(9, ops));
    // Loader counters per slot: contexts, teardowns, modules loaded, cache
    // hits, built-in imports, rollbacks, imports not found, files read,
    // names rejected. Each slot's dispatcher writes its own.
    mp_obj_t loaders[SLOTS];
    for (uint8_t i = 0; i < SLOTS; ++i) {
        zl_stats_t l = zl_stats(i);
        mp_obj_t v[9] = {
            mp_obj_new_int_from_uint(l.contexts), mp_obj_new_int_from_uint(l.teardowns),
            mp_obj_new_int_from_uint(l.loaded), mp_obj_new_int_from_uint(l.cache_hits),
            mp_obj_new_int_from_uint(l.builtins), mp_obj_new_int_from_uint(l.rollbacks),
            mp_obj_new_int_from_uint(l.not_found), mp_obj_new_int_from_uint(l.files_read),
            mp_obj_new_int_from_uint(l.paths_rejected),
        };
        loaders[i] = mp_obj_new_tuple(9, v);
    }
    put(d, MP_QSTR_loader, mp_obj_new_tuple(SLOTS, loaders));
    // IPC (S01): registered, unregistered, requests, taken, replies,
    // results, timeouts, peer gone, missing, busy, limit, stale replies,
    // abandoned, deepest queue, most records, longest message.
    zi_stats_t ipc = zi_stats();
    const uint32_t ipc_v[16] = {
        ipc.registered, ipc.unregistered, ipc.requests, ipc.taken, ipc.replies, ipc.results, ipc.timeouts,
        ipc.peer_gone, ipc.missing, ipc.busy, ipc.limit, ipc.stale_replies, ipc.abandoned, ipc.queue_max,
        ipc.records_max, ipc.bytes_max,
    };
    mp_obj_t ipc_o[16];
    for (size_t i = 0; i < 16; ++i) {
        ipc_o[i] = mp_obj_new_int_from_uint(ipc_v[i]);
    }
    put(d, MP_QSTR_ipc, mp_obj_new_tuple(16, ipc_o));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_stats_obj, zeniba_stats);

static mp_obj_t zeniba_last_panic(void) {
    zeniba_panic_record_t record;
    if (!zeniba_panic_report(&record)) {
        return mp_const_none;
    }
    mp_obj_t fields[] = {
        MP_OBJ_NEW_SMALL_INT(record.core),
        mp_obj_new_int_from_uint(record.file_id),
        MP_OBJ_NEW_SMALL_INT(record.line),
    };
    return mp_obj_new_tuple(MP_ARRAY_SIZE(fields), fields);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_last_panic_obj, zeniba_last_panic);

static const mp_rom_map_elem_t zeniba_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zeniba) },
    { MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&zeniba_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_register), MP_ROM_PTR(&zeniba_register_obj) },
    { MP_ROM_QSTR(MP_QSTR_register_package), MP_ROM_PTR(&zeniba_register_package_obj) },
    { MP_ROM_QSTR(MP_QSTR_after), MP_ROM_PTR(&zeniba_after_obj) },
    { MP_ROM_QSTR(MP_QSTR_listen), MP_ROM_PTR(&zeniba_listen_obj) },
    { MP_ROM_QSTR(MP_QSTR_cancel), MP_ROM_PTR(&zeniba_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_read), MP_ROM_PTR(&zeniba_read_obj) },
    { MP_ROM_QSTR(MP_QSTR_path), MP_ROM_PTR(&zeniba_path_obj) },
    { MP_ROM_QSTR(MP_QSTR_signal), MP_ROM_PTR(&zeniba_signal_obj) },
    { MP_ROM_QSTR(MP_QSTR_modules), MP_ROM_PTR(&zeniba_modules_obj) },
    { MP_ROM_QSTR(MP_QSTR_operations), MP_ROM_PTR(&zeniba_operations_obj) },
    { MP_ROM_QSTR(MP_QSTR_worker_loop), MP_ROM_PTR(&zeniba_worker_loop_obj) },
    { MP_ROM_QSTR(MP_QSTR_worker_ready), MP_ROM_PTR(&zeniba_worker_ready_obj) },
    { MP_ROM_QSTR(MP_QSTR_run), MP_ROM_PTR(&zeniba_run_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch_foreground), MP_ROM_PTR(&zeniba_launch_foreground_obj) },
    { MP_ROM_QSTR(MP_QSTR_spawn_worker), MP_ROM_PTR(&zeniba_spawn_worker_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zeniba_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_post), MP_ROM_PTR(&zeniba_post_obj) },
    { MP_ROM_QSTR(MP_QSTR_occupant), MP_ROM_PTR(&zeniba_occupant_obj) },
    { MP_ROM_QSTR(MP_QSTR_phase), MP_ROM_PTR(&zeniba_phase_obj) },
    { MP_ROM_QSTR(MP_QSTR_owner), MP_ROM_PTR(&zeniba_owner_obj) },
    { MP_ROM_QSTR(MP_QSTR_queued), MP_ROM_PTR(&zeniba_queued_obj) },
    { MP_ROM_QSTR(MP_QSTR_press_home), MP_ROM_PTR(&zeniba_press_home_obj) },
    { MP_ROM_QSTR(MP_QSTR_take_home), MP_ROM_PTR(&zeniba_take_home_obj) },
    { MP_ROM_QSTR(MP_QSTR_resume), MP_ROM_PTR(&zeniba_resume_obj) },
    { MP_ROM_QSTR(MP_QSTR_notices), MP_ROM_PTR(&zeniba_notices_obj) },
    { MP_ROM_QSTR(MP_QSTR_roots), MP_ROM_PTR(&zeniba_roots_obj) },
    { MP_ROM_QSTR(MP_QSTR_current), MP_ROM_PTR(&zeniba_current_obj) },
    { MP_ROM_QSTR(MP_QSTR_core), MP_ROM_PTR(&zeniba_core_obj) },
    { MP_ROM_QSTR(MP_QSTR_world_stopped), MP_ROM_PTR(&zeniba_world_stopped_obj) },
    { MP_ROM_QSTR(MP_QSTR_core1_state), MP_ROM_PTR(&zeniba_core1_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_core1_reusable), MP_ROM_PTR(&zeniba_core1_reusable_obj) },
    { MP_ROM_QSTR(MP_QSTR_retire_core1), MP_ROM_PTR(&zeniba_retire_core1_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zeniba_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_last_panic), MP_ROM_PTR(&zeniba_last_panic_obj) },
    { MP_ROM_QSTR(MP_QSTR_EXIT), MP_ROM_PTR(&exit_obj) },
    { MP_ROM_QSTR(MP_QSTR_BUSY), MP_ROM_INT(ZENIBA_ERR_BUSY) },
    { MP_ROM_QSTR(MP_QSTR_DENIED), MP_ROM_INT(ZENIBA_ERR_DENIED) },
    { MP_ROM_QSTR(MP_QSTR_STALE), MP_ROM_INT(ZENIBA_ERR_STALE) },
    { MP_ROM_QSTR(MP_QSTR_STOPPING), MP_ROM_INT(ZENIBA_ERR_STOPPING) },
    { MP_ROM_QSTR(MP_QSTR_FULL), MP_ROM_INT(ZENIBA_ERR_FULL) },
};
static MP_DEFINE_CONST_DICT(zeniba_module_globals, zeniba_module_globals_table);

const mp_obj_module_t zeniba_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&zeniba_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR__zeniba, zeniba_module);

#ifdef ZENIBA_PANIC_TEST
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
#endif
