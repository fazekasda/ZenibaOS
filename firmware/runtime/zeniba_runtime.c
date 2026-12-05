// SPDX-License-Identifier: Apache-2.0
//
// ZenibaOS runtime adapter for threaded RP2 MicroPython (task P04).
//
// Two persistent dispatch loops share one VM. Core 0 runs `_zeniba.run()`:
// it owns the Rust supervisor, runs foreground callbacks itself and relays
// worker commands through a one-entry mailbox. Core 1 runs
// `_zeniba.worker_loop()`, started once with `_thread.start_new_thread`, and
// runs worker callbacks. Every Python call happens under nlr_push, so an
// exception lands here and becomes a bounded status for Rust. No Python code
// runs while this file holds a native lock.
//
// Garbage collection stops the world. The build wraps the port's gc_collect()
// (`--wrap=gc_collect`, see micropython.cmake). The collecting core takes the
// GC mutex, parks the other core in an interrupt that spills its registers
// onto its own stack, collects, and then releases it. docs/threaded-vm.md
// describes the design, the lock order, the measurements and the bench
// procedure.

#include <string.h>

#include "py/gc.h"
#include "py/mphal.h"
#include "py/mpthread.h"
#include "py/runtime.h"
#include "shared/runtime/gchelper.h"

#include "hardware/irq.h"
#include "hardware/sync.h"
#include "pico/multicore.h"
#include "pico/platform.h"
#include "pico/time.h"

#include "zeniba_supervisor.h"

#if !MICROPY_PY_THREAD || MICROPY_PY_THREAD_GIL
#error "the ZenibaOS runtime needs RP2 threading without a GIL"
#endif

#define SLOTS 2
// AppRef values 1..ZENIBA_APPS index the registry.
#define ZENIBA_APPS 8
#define NOTICE_RING 16
#define STACK_PAINT 0x5aa5c33cu
#define HEAP_SAMPLE_US 50000u
// How long a collection waits for the other core to park before it gives up
// and collects nothing. See __wrap_gc_collect.
#define PARK_TIMEOUT_US 250000u
// How long run() keeps answering Stop handshakes before an exception leaves.
#define DRAIN_TIMEOUT_US 2000000u

// GC roots. The registry holds app factories, `instances` the live app object
// of each slot and `contexts` the ctx object passed to its callbacks. A slot's
// entries are set by its dispatcher at launch and cleared at stop.
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_registry[8]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_instances[2]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_contexts[2]);

extern uint8_t __StackTop, __StackBottom;

// Provided by the port (gc_collect in ports/rp2/main.c) and by
// shared/runtime/gchelper_thumb1.s.
void __real_gc_collect(void);
void __wrap_gc_collect(void);
uintptr_t gc_helper_get_regs_and_sp(uintptr_t *regs);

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
// the mailbox under the mailbox lock, so stats() never reads a half-written
// record.
typedef struct {
    slot_stats_t slot;
    uint32_t stack_size;
    uint32_t stack_peak;
    uint32_t stack_base;
    uint32_t lock_violations;
    uint32_t wrong_core;
    uint32_t refused;
} telemetry_t;

typedef struct {
    zeniba_command_t command;
    zeniba_ack_t ack;
    telemetry_t telemetry;
    bool command_full;
    bool ack_full;
} mailbox_t;

// Collection counters of one core. Written only while holding the GC mutex.
typedef struct {
    // Collections that ran, by situation: the other core parked, the other
    // core not running, or running without the park interrupt.
    uint32_t parked;
    uint32_t alone;
    uint32_t unparked;
    // Collections refused because the other core did not park in time, or
    // because a finaliser asked for one inside a collection.
    uint32_t timed_out;
    uint32_t nested;
    uint32_t max_us;
    uint32_t park_max_us;
} gc_stats_t;

static const mp_obj_base_t exit_obj = {&mp_type_object};

static slot_stats_t slots[SLOTS];
static core_state_t cores[2];
static mailbox_t worker_box;
static spin_lock_t *box_lock;

// Core 0 only.
static bool initialized;
static bool in_loop;
static bool registry_frozen;
static bool worker_outstanding;
static bool interrupt_pending;
static zeniba_notice_t notices[NOTICE_RING];
static uint32_t notice_head, notice_count, notices_dropped;
static uint32_t acks_rejected, last_ack_error;
static uint32_t heap_peak_used, heap_total, heap_last_sample;
static uint32_t drains, drains_abandoned;

// Written by core 1 when its loop starts. Cleared by init.
static volatile bool worker_ready;

// Stop-the-world state. park_bell is claimed once per boot and survives soft
// resets, like box_lock.
static int park_bell = -1;
// True once the core has the park interrupt enabled.
static volatile bool park_capable[2];
// Epoch the core must park under, or 0. Written by the collecting core.
static volatile uint32_t park_request[2];
// Epoch the core is parked under, or 0. Written by the core itself.
static volatile uint32_t park_ack[2];
// Guarded by the GC mutex.
static uint32_t park_epoch;
static uint32_t collector; // 1 + the collecting core, or 0
static gc_stats_t gc_stats[2];

static inline uint32_t core(void) {
    return get_core_num();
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

// ---- stop-the-world collection ----
//
// Upstream rp2 collects while the other core keeps running. It scans the
// other core's whole stack but not its registers, and the other core can move
// a pointer from an unscanned place to a scanned one during the mark. Here
// the collector parks the other core first:
//
//   1. The collector takes the GC mutex. From then on the other core cannot
//      allocate, and a second collector waits for the mutex.
//   2. It writes a fresh epoch to park_request[peer] and rings the peer's
//      doorbell. The doorbell interrupt runs at the lowest priority, so it
//      enters only from thread mode, after any other handler returns.
//   3. The interrupt entry pushes r0-r3, r12, lr and pc onto the interrupted
//      stack. park_here() stores r4-r11 into a local array on the same stack.
//      Each callee-saved value is now either in that array or saved by a
//      frame between the interrupt and park_here(). Then it publishes the
//      epoch in park_ack[peer] and waits.
//   4. The collector sees the epoch, so the peer's registers are in memory
//      and the peer changes nothing. The port's collector scans the peer's
//      whole stack: core 0's linker stack region from core 1, or the GC heap
//      block holding core 1's stack from core 0.
//   5. After the sweep the collector clears park_request[peer], signals the
//      event and releases the GC mutex. The peer returns from the interrupt.
//
// A core that waits for the GC mutex waits with interrupts enabled, so it
// parks. Two collections are serialized by the mutex, and only the mutex
// holder ever rings a doorbell, so the cores never park each other.

static MP_NOINLINE void park_here(uint32_t me, uint32_t epoch) {
    gc_helper_regs_t regs;
    gc_helper_get_regs_and_sp(regs);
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

static void park_isr(void) {
    uint32_t me = core();
    multicore_doorbell_clear_current_core((uint)park_bell);
    __dmb();
    uint32_t epoch = park_request[me];
    if (epoch != 0) {
        park_here(me, epoch);
    }
}

// Lets the other core park this one. Core 0 calls it from init(), core 1 from
// the worker loop. The vector table is shared, so the handler is installed
// once; priority and enable are per core.
static void park_enable_this_core(void) {
    uint irq = multicore_doorbell_irq_num((uint)park_bell);
    if (irq_get_exclusive_handler(irq) != park_isr) {
        irq_set_exclusive_handler(irq, park_isr);
    }
    irq_set_priority(irq, PICO_LOWEST_IRQ_PRIORITY);
    multicore_doorbell_clear_current_core((uint)park_bell);
    irq_set_enabled(irq, true);
    __dmb();
    park_capable[core()] = true;
}

// Every caller of gc_collect() outside the port's main.c reaches this instead:
// gc_alloc() when the heap is full or past its threshold, gc.collect(),
// pyexec and the TLS module. The audit checks the call sites.
void __wrap_gc_collect(void) {
    mp_thread_recursive_mutex_lock(&MP_STATE_MEM(gc_mutex), 1);
    uint32_t me = core(), peer = 1 - me;
    gc_stats_t *g = &gc_stats[me];
    if (collector != 0) {
        // A finaliser asked for a collection during the sweep. The port's
        // collector does not nest, and the peer is already parked.
        g->nested++;
        mp_thread_recursive_mutex_unlock(&MP_STATE_MEM(gc_mutex));
        return;
    }
    uint32_t began = time_us_32();
    uint32_t epoch = 0;
    // mpthreadport sets core1_entry while a thread runs on core 1.
    bool peer_running = me == 1 || core1_entry != NULL;
    if (!peer_running) {
        g->alone++;
    } else if (!park_capable[peer]) {
        // A core 1 thread that is not the worker loop, or the worker loop
        // before it enabled its interrupt. Upstream behaviour; counted.
        g->unparked++;
    } else {
        park_epoch = park_epoch + 1 == 0 ? 1 : park_epoch + 1;
        epoch = park_epoch;
        park_request[peer] = epoch;
        __dmb();
        multicore_doorbell_set_other_core((uint)park_bell);
        while (park_ack[peer] != epoch) {
            if (time_us_32() - began >= PARK_TIMEOUT_US) {
                // The peer has interrupts masked for too long, for example
                // allocating inside machine.disable_irq(). Collecting now
                // would be unsafe, so collect nothing. gc_alloc() then
                // reports MemoryError instead of freeing live objects.
                park_request[peer] = 0;
                __dmb();
                __sev();
                g->timed_out++;
                mp_thread_recursive_mutex_unlock(&MP_STATE_MEM(gc_mutex));
                return;
            }
            tight_loop_contents();
        }
        __dmb();
        uint32_t latency = time_us_32() - began;
        if (latency > g->park_max_us) {
            g->park_max_us = latency;
        }
        g->parked++;
    }
    collector = me + 1;
    __real_gc_collect();
    collector = 0;
    if (epoch != 0) {
        __dmb();
        park_request[peer] = 0;
        __dmb();
        __sev();
    }
    uint32_t took = time_us_32() - began;
    if (took > g->max_us) {
        g->max_us = took;
    }
    mp_thread_recursive_mutex_unlock(&MP_STATE_MEM(gc_mutex));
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

static void sample_heap(void) {
    gc_info_t info;
    gc_info(&info);
    heap_total = info.total;
    if (info.used > heap_peak_used) {
        heap_peak_used = info.used;
    }
    heap_last_sample = time_us_32();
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

// Runs the Python side of a launch or event. Raises on any guest error.
static mp_obj_t guest_call(const zeniba_command_t *cmd) {
    mp_obj_t *instance = &MP_STATE_VM(zeniba_instances)[cmd->slot];
    mp_obj_t *ctx = &MP_STATE_VM(zeniba_contexts)[cmd->slot];
    if (cmd->kind == ZENIBA_COMMAND_LAUNCH) {
        mp_obj_t factory = MP_STATE_VM(zeniba_registry)[cmd->arg - 1];
        mp_obj_t ctx_items[2] = {MP_OBJ_NEW_SMALL_INT(cmd->slot), mp_obj_new_int_from_uint(cmd->generation)};
        *ctx = mp_obj_new_tuple(2, ctx_items);
        *instance = mp_call_function_0(factory);
        mp_obj_t start[3];
        mp_load_method(*instance, MP_QSTR_start, start);
        start[2] = *ctx;
        return mp_call_method_n_kw(1, 0, start);
    }
    mp_obj_t on_event[5];
    mp_load_method(*instance, MP_QSTR_on_event, on_event);
    on_event[2] = *ctx;
    on_event[3] = MP_OBJ_NEW_SMALL_INT(cmd->event_kind);
    on_event[4] = mp_obj_new_int_from_uint(cmd->arg);
    return mp_call_method_n_kw(3, 0, on_event);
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
        // Release the instance's roots. Timers, transfers and registrations
        // join this list as services gain per-instance handles (P05, P07).
        // A Stop is always answered with Continue, so it runs here even on
        // the wrong core, which the counter above reports.
        MP_STATE_VM(zeniba_instances)[cmd->slot] = MP_OBJ_NULL;
        MP_STATE_VM(zeniba_contexts)[cmd->slot] = MP_OBJ_NULL;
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
    } else {
        s->events++;
        if (s->generation != cmd->generation || MP_STATE_VM(zeniba_instances)[cmd->slot] == MP_OBJ_NULL) {
            record_error(s, ack, ZENIBA_ERROR(ZENIBA_EXC_NO_CONTEXT, 0), MP_QSTRnull);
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
        mp_obj_t result = guest_call(cmd);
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

static void acknowledge(const zeniba_ack_t *ack) {
    int32_t rc = zeniba_sv_acknowledge(ack);
    if (rc != ZENIBA_OK) {
        acks_rejected++;
        last_ack_error = (uint32_t)rc;
    }
}

static void drain_notices(void) {
    zeniba_notice_t n;
    while (zeniba_sv_take_notice(&n) == 1) {
        if (notice_count == NOTICE_RING) {
            notices_dropped++;
            continue;
        }
        notices[(notice_head + notice_count) % NOTICE_RING] = n;
        notice_count++;
    }
}

static bool stopping(uint8_t slot) {
    return zeniba_sv_phase(slot) == ZENIBA_PHASE_STOPPING;
}

// Collects the worker's acknowledgement and hands it its next command. With
// `stops_only`, a new command goes out only while the worker is stopping, so
// it can only be the Stop. Returns true if anything moved.
static bool service_worker(bool stops_only) {
    bool moved = false;
    if (worker_outstanding) {
        zeniba_ack_t ack;
        bool have = false;
        uint32_t irq = lock_box();
        if (worker_box.ack_full) {
            ack = worker_box.ack;
            worker_box.ack_full = false;
            have = true;
        }
        unlock_box(irq);
        if (have) {
            worker_outstanding = false;
            acknowledge(&ack);
            moved = true;
        }
    }
    if (!worker_outstanding && worker_ready && (!stops_only || stopping(ZENIBA_SLOT_WORKER))) {
        zeniba_command_t cmd;
        if (zeniba_sv_next_command(ZENIBA_SLOT_WORKER, &cmd) == 1) {
            uint32_t irq = lock_box();
            worker_box.command = cmd;
            worker_box.command_full = true;
            unlock_box(irq);
            __sev();
            worker_outstanding = true;
            moved = true;
        }
    }
    return moved;
}

static bool service_foreground(void) {
    zeniba_command_t cmd;
    if (zeniba_sv_next_command(ZENIBA_SLOT_FOREGROUND, &cmd) != 1) {
        return false;
    }
    zeniba_ack_t ack;
    dispatch(&cmd, &ack);
    acknowledge(&ack);
    return true;
}

// Answers outstanding Stop handshakes before an exception leaves run(). A
// foreground that raised KeyboardInterrupt is stopping, and so is a worker it
// owned. The foreground's Stop runs here at once. The worker's Stop goes out
// when its current callback returns. Nothing else is dispatched, no Python
// runs on core 0 and a second Ctrl-C stays pending. If the worker is still
// inside a callback after DRAIN_TIMEOUT_US, run() gives up waiting, so a
// worker that never returns cannot hold the console. The next run() finishes
// the handshake. stats() counts both cases.
static void drain_stops(void) {
    if (!stopping(ZENIBA_SLOT_FOREGROUND) && !stopping(ZENIBA_SLOT_WORKER)) {
        return;
    }
    drains++;
    uint32_t began = time_us_32();
    while (stopping(ZENIBA_SLOT_FOREGROUND) || stopping(ZENIBA_SLOT_WORKER)) {
        bool moved = service_worker(true);
        if (stopping(ZENIBA_SLOT_FOREGROUND)) {
            moved |= service_foreground();
        }
        drain_notices();
        if (!moved) {
            if (time_us_32() - began >= DRAIN_TIMEOUT_US) {
                drains_abandoned++;
                return;
            }
            tight_loop_contents();
        }
    }
}

// ---- Python bindings ----

static mp_obj_t zeniba_init(void) {
    require_core0();
    if (in_loop) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("run() is active"));
    }
    // mpthreadport sets core1_entry while a thread runs on core 1 and clears
    // it when a soft reset stops the core. Reinitializing under a live worker
    // loop would pull its state away mid-callback.
    if (core1_entry != NULL) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("core 1 is running; soft reset first"));
    }
    if (box_lock == NULL) {
        box_lock = spin_lock_instance((uint)spin_lock_claim_unused(true));
    } else {
        // A soft reset can stop core 1 while it holds the mailbox lock.
        spin_unlock_unsafe(box_lock);
    }
    if (park_bell < 0) {
        park_bell = multicore_doorbell_claim_unused(0x3, true);
    }
    // Core 1 is stopped, so it is neither parked nor collecting.
    park_capable[1] = false;
    park_request[1] = 0;
    park_ack[1] = 0;
    park_enable_this_core();
    mp_thread_recursive_mutex_lock(&MP_STATE_MEM(gc_mutex), 1);
    memset(gc_stats, 0, sizeof(gc_stats));
    mp_thread_recursive_mutex_unlock(&MP_STATE_MEM(gc_mutex));

    zeniba_sv_reset();
    memset(slots, 0, sizeof(slots));
    memset(&worker_box, 0, sizeof(worker_box));
    for (size_t i = 0; i < ZENIBA_APPS; ++i) {
        MP_STATE_VM(zeniba_registry)[i] = MP_OBJ_NULL;
    }
    for (size_t i = 0; i < SLOTS; ++i) {
        MP_STATE_VM(zeniba_instances)[i] = MP_OBJ_NULL;
        MP_STATE_VM(zeniba_contexts)[i] = MP_OBJ_NULL;
    }
    memset(cores, 0, sizeof(cores));
    cores[0].thread = mp_thread_get_state();
    registry_frozen = false;
    worker_outstanding = false;
    worker_ready = false;
    interrupt_pending = false;
    notice_head = notice_count = notices_dropped = 0;
    acks_rejected = last_ack_error = 0;
    drains = drains_abandoned = 0;
    heap_peak_used = 0;
    paint_stack((uint32_t *)&__StackBottom, (uint32_t *)&__StackTop);
    sample_heap();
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

// Copies core 1's telemetry into the mailbox. Called on core 1 only.
static void publish_worker_telemetry(void) {
    telemetry_t t;
    own_telemetry(&t, true);
    uint32_t irq = lock_box();
    worker_box.telemetry = t;
    unlock_box(irq);
}

// Persistent worker dispatcher. Start it once per boot with
// _thread.start_new_thread(_zeniba.worker_loop, ()). It never returns.
static mp_obj_t zeniba_worker_loop(void) {
    if (core() != 1) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("worker loop belongs on core 1"));
    }
    if (!initialized || worker_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("init() first, once per boot"));
    }
    park_enable_this_core();
    core_state_t *c = &cores[1];
    c->generation = 0;
    c->locks_held = 0;
    c->thread = mp_thread_get_state();
    // modthread placed the thread state near the top of this stack and set
    // stack_limit to the usable size below it.
    char *top = MP_STATE_THREAD(stack_top);
    paint_stack((uint32_t *)(top - MP_STATE_THREAD(stack_limit)), (uint32_t *)top);
    publish_worker_telemetry();
    __dmb();
    worker_ready = true;
    for (uint32_t dispatched = 0;; ++dispatched) {
        zeniba_command_t cmd;
        bool have = false;
        uint32_t irq = lock_box();
        if (worker_box.command_full) {
            cmd = worker_box.command;
            worker_box.command_full = false;
            have = true;
        }
        unlock_box(irq);
        if (!have) {
            __wfe();
            continue;
        }
        zeniba_ack_t ack;
        dispatch(&cmd, &ack);
        // The stack scan reads up to 16 KiB of PSRAM, so not every time.
        telemetry_t t;
        own_telemetry(&t, dispatched % 16 == 0);
        irq = lock_box();
        worker_box.telemetry = t;
        worker_box.ack = ack;
        worker_box.ack_full = true;
        unlock_box(irq);
        __sev();
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_worker_loop_obj, zeniba_worker_loop);

static mp_obj_t zeniba_worker_is_ready(void) {
    return mp_obj_new_bool(worker_ready);
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_worker_ready_obj, zeniba_worker_is_ready);

// Persistent foreground dispatcher: runs for `ms` milliseconds, then returns
// to the caller (the system code standing in for the shell). An exception
// that ends it, Ctrl-C included, leaves only after drain_stops().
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
            bool moved = service_worker(false);
            moved |= service_foreground();
            drain_notices();
            if (time_us_32() - heap_last_sample >= HEAP_SAMPLE_US) {
                sample_heap();
            }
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
        drain_stops();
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
    int32_t rc = zeniba_sv_post_event((uint8_t)mp_obj_get_int(args[0]), mp_obj_get_int_truncated(args[1]),
        (uint16_t)mp_obj_get_int(args[2]), mp_obj_get_int_truncated(args[3]));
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

// Returns and clears queued notices as (kind, slot, generation, reason, detail).
static mp_obj_t zeniba_notices(void) {
    require_ready();
    drain_notices();
    mp_obj_t list = mp_obj_new_list(0, NULL);
    while (notice_count > 0) {
        const zeniba_notice_t *n = &notices[notice_head];
        mp_obj_t items[5] = {
            MP_OBJ_NEW_SMALL_INT(n->kind), MP_OBJ_NEW_SMALL_INT(n->slot),
            mp_obj_new_int_from_uint(n->generation), MP_OBJ_NEW_SMALL_INT(n->reason),
            mp_obj_new_int_from_uint(n->detail),
        };
        mp_obj_list_append(list, mp_obj_new_tuple(5, items));
        notice_head = (notice_head + 1) % NOTICE_RING;
        notice_count--;
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_notices_obj, zeniba_notices);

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

static mp_obj_t pair(uint32_t a, uint32_t b) {
    mp_obj_t items[2] = {mp_obj_new_int_from_uint(a), mp_obj_new_int_from_uint(b)};
    return mp_obj_new_tuple(2, items);
}

static void put(mp_obj_t dict, qstr key, mp_obj_t value) {
    mp_obj_dict_store(dict, MP_OBJ_NEW_QSTR(key), value);
}

static mp_obj_t zeniba_stats(void) {
    require_ready();
    sample_heap();
    // Snapshots first, then the allocations that build the dict.
    telemetry_t f, w;
    own_telemetry(&f, true);
    uint32_t irq = lock_box();
    w = worker_box.telemetry;
    unlock_box(irq);
    gc_stats_t g[2];
    mp_thread_recursive_mutex_lock(&MP_STATE_MEM(gc_mutex), 1);
    memcpy(g, gc_stats, sizeof(g));
    mp_thread_recursive_mutex_unlock(&MP_STATE_MEM(gc_mutex));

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
    put(d, MP_QSTR_heap_total, mp_obj_new_int_from_uint(heap_total));
    put(d, MP_QSTR_heap_peak_used, mp_obj_new_int_from_uint(heap_peak_used));
    put(d, MP_QSTR_acks_rejected, pair(acks_rejected, last_ack_error));
    put(d, MP_QSTR_lock_violations, pair(f.lock_violations, w.lock_violations));
    put(d, MP_QSTR_wrong_core, pair(f.wrong_core, w.wrong_core));
    put(d, MP_QSTR_core1_refused, mp_obj_new_int_from_uint(w.refused));
    put(d, MP_QSTR_notices_dropped, pair(notices_dropped, zeniba_sv_notices_dropped()));
    put(d, MP_QSTR_drains, pair(drains, drains_abandoned));
    // GC counters per collecting core, as (core 0, core 1).
    put(d, MP_QSTR_gc_parked, pair(g[0].parked, g[1].parked));
    put(d, MP_QSTR_gc_alone, pair(g[0].alone, g[1].alone));
    put(d, MP_QSTR_gc_unparked, pair(g[0].unparked, g[1].unparked));
    put(d, MP_QSTR_gc_timed_out, pair(g[0].timed_out, g[1].timed_out));
    put(d, MP_QSTR_gc_nested, pair(g[0].nested, g[1].nested));
    put(d, MP_QSTR_gc_max_us, pair(g[0].max_us, g[1].max_us));
    put(d, MP_QSTR_gc_park_max_us, pair(g[0].park_max_us, g[1].park_max_us));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_stats_obj, zeniba_stats);

static const mp_rom_map_elem_t zeniba_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__zeniba) },
    { MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&zeniba_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_register), MP_ROM_PTR(&zeniba_register_obj) },
    { MP_ROM_QSTR(MP_QSTR_worker_loop), MP_ROM_PTR(&zeniba_worker_loop_obj) },
    { MP_ROM_QSTR(MP_QSTR_worker_ready), MP_ROM_PTR(&zeniba_worker_ready_obj) },
    { MP_ROM_QSTR(MP_QSTR_run), MP_ROM_PTR(&zeniba_run_obj) },
    { MP_ROM_QSTR(MP_QSTR_launch_foreground), MP_ROM_PTR(&zeniba_launch_foreground_obj) },
    { MP_ROM_QSTR(MP_QSTR_spawn_worker), MP_ROM_PTR(&zeniba_spawn_worker_obj) },
    { MP_ROM_QSTR(MP_QSTR_stop), MP_ROM_PTR(&zeniba_stop_obj) },
    { MP_ROM_QSTR(MP_QSTR_post), MP_ROM_PTR(&zeniba_post_obj) },
    { MP_ROM_QSTR(MP_QSTR_occupant), MP_ROM_PTR(&zeniba_occupant_obj) },
    { MP_ROM_QSTR(MP_QSTR_phase), MP_ROM_PTR(&zeniba_phase_obj) },
    { MP_ROM_QSTR(MP_QSTR_notices), MP_ROM_PTR(&zeniba_notices_obj) },
    { MP_ROM_QSTR(MP_QSTR_current), MP_ROM_PTR(&zeniba_current_obj) },
    { MP_ROM_QSTR(MP_QSTR_core), MP_ROM_PTR(&zeniba_core_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&zeniba_stats_obj) },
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
