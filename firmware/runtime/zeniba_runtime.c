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
// runs while this file holds a native lock. docs/threaded-vm.md describes the
// design, the measurements and the bench procedure.

#include <string.h>

#include "py/gc.h"
#include "py/mphal.h"
#include "py/mpthread.h"
#include "py/runtime.h"

#include "hardware/sync.h"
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

// GC roots. The registry holds app factories, `instances` the live app object
// of each slot and `contexts` the ctx object passed to its callbacks. A slot's
// entries are set by its dispatcher at launch and cleared at stop.
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_registry[8]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_instances[2]);
MP_REGISTER_ROOT_POINTER(mp_obj_t zeniba_contexts[2]);

extern uint8_t __StackTop, __StackBottom;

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
} core_state_t;

typedef struct {
    zeniba_command_t command;
    zeniba_ack_t ack;
    bool command_full;
    bool ack_full;
} mailbox_t;

static const mp_obj_base_t exit_obj = {&mp_type_object};

static slot_stats_t slots[SLOTS];
static core_state_t cores[2];
static mailbox_t worker_box;
static spin_lock_t *box_lock;

// Core 0 only.
static bool initialized;
static bool in_loop;
static bool worker_outstanding;
static bool interrupt_pending;
static zeniba_notice_t notices[NOTICE_RING];
static uint32_t notice_head, notice_count, notices_dropped;
static uint32_t acks_rejected, last_ack_error;
static uint32_t heap_peak_used, heap_total, heap_last_sample;

// Written by core 1 when its loop starts. Cleared by init.
static volatile bool worker_ready;

// Counters touched by both cores. Single-word stores, read for reporting only.
static volatile uint32_t lock_violations, wrong_core, core1_refused;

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

// Deepest use of the painted stack in bytes, measured from its top.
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
// The command's slot must belong to this core.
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

    if (cmd->kind == ZENIBA_COMMAND_STOP) {
        // Release the instance's roots. Timers, transfers and registrations
        // join this list as services gain per-instance handles (P05, P07).
        MP_STATE_VM(zeniba_instances)[cmd->slot] = MP_OBJ_NULL;
        MP_STATE_VM(zeniba_contexts)[cmd->slot] = MP_OBJ_NULL;
        s->generation = 0;
        s->stops++;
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
    if (core() != cmd->slot) {
        wrong_core++;
        record_error(s, ack, ZENIBA_ERROR(ZENIBA_EXC_WRONG_CORE, core()), MP_QSTRnull);
        return;
    }
    if (c->locks_held != 0) {
        lock_violations++;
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
        core1_refused++;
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

// Collects the worker's acknowledgement and hands it its next command.
// Returns true if anything moved.
static bool service_worker(void) {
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
    if (!worker_outstanding && worker_ready) {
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
    cores[0].generation = 0;
    cores[0].locks_held = 0;
    cores[0].thread = mp_thread_get_state();
    worker_outstanding = false;
    worker_ready = false;
    interrupt_pending = false;
    notice_head = notice_count = notices_dropped = 0;
    acks_rejected = last_ack_error = 0;
    lock_violations = wrong_core = core1_refused = 0;
    heap_peak_used = 0;
    paint_stack((uint32_t *)&__StackBottom, (uint32_t *)&__StackTop);
    sample_heap();
    initialized = true;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(zeniba_init_obj, zeniba_init);

static mp_obj_t zeniba_register(mp_obj_t app_in, mp_obj_t factory) {
    require_ready();
    mp_int_t app = mp_obj_get_int(app_in);
    if (app < 1 || app > ZENIBA_APPS || !mp_obj_is_callable(factory)) {
        mp_raise_ValueError(MP_ERROR_TEXT("app 1..8 and a callable"));
    }
    MP_STATE_VM(zeniba_registry)[app - 1] = factory;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(zeniba_register_obj, zeniba_register);

// Persistent worker dispatcher. Start it once per boot with
// _thread.start_new_thread(_zeniba.worker_loop, ()). It never returns.
static mp_obj_t zeniba_worker_loop(void) {
    if (core() != 1) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("worker loop belongs on core 1"));
    }
    if (!initialized || worker_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("init() first, once per boot"));
    }
    core_state_t *c = &cores[1];
    c->generation = 0;
    c->locks_held = 0;
    c->thread = mp_thread_get_state();
    // modthread placed the thread state near the top of this stack and set
    // stack_limit to the usable size below it.
    char *top = MP_STATE_THREAD(stack_top);
    paint_stack((uint32_t *)(top - MP_STATE_THREAD(stack_limit)), (uint32_t *)top);
    worker_ready = true;
    for (;;) {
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
        irq = lock_box();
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
// to the caller (the system code standing in for the shell).
static mp_obj_t zeniba_run(mp_obj_t ms_in) {
    require_ready();
    if (in_loop) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("run() is not reentrant"));
    }
    uint32_t ms = (uint32_t)mp_obj_get_int(ms_in);
    uint32_t began = mp_hal_ticks_ms();
    in_loop = true;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        for (;;) {
            bool moved = service_worker();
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
    const slot_stats_t *f = &slots[0], *w = &slots[1];
    mp_obj_t d = mp_obj_new_dict(0);
    put(d, MP_QSTR_launches, pair(f->launches, w->launches));
    put(d, MP_QSTR_events, pair(f->events, w->events));
    put(d, MP_QSTR_stops, pair(f->stops, w->stops));
    put(d, MP_QSTR_raised, pair(f->raised, w->raised));
    put(d, MP_QSTR_exits, pair(f->exits, w->exits));
    put(d, MP_QSTR_max_callback_us, pair(f->max_callback_us, w->max_callback_us));
    put(d, MP_QSTR_last_error, pair(f->last_error, w->last_error));
    mp_obj_t types[2] = {
        f->last_error_type ? MP_OBJ_NEW_QSTR(f->last_error_type) : mp_const_none,
        w->last_error_type ? MP_OBJ_NEW_QSTR(w->last_error_type) : mp_const_none,
    };
    put(d, MP_QSTR_last_error_type, mp_obj_new_tuple(2, types));
    const core_state_t *c0 = &cores[0], *c1 = &cores[1];
    put(d, MP_QSTR_stack_size, pair((uint32_t)((uint8_t *)c0->top - (uint8_t *)c0->paint_lo),
        c1->paint_lo ? (uint32_t)((uint8_t *)c1->top - (uint8_t *)c1->paint_lo) : 0));
    put(d, MP_QSTR_stack_peak, pair(stack_peak(c0), stack_peak(c1)));
    put(d, MP_QSTR_stack_core1_base, mp_obj_new_int_from_uint((uintptr_t)c1->paint_lo));
    put(d, MP_QSTR_heap_total, mp_obj_new_int_from_uint(heap_total));
    put(d, MP_QSTR_heap_peak_used, mp_obj_new_int_from_uint(heap_peak_used));
    put(d, MP_QSTR_acks_rejected, pair(acks_rejected, last_ack_error));
    put(d, MP_QSTR_lock_violations, mp_obj_new_int_from_uint(lock_violations));
    put(d, MP_QSTR_wrong_core, mp_obj_new_int_from_uint(wrong_core));
    put(d, MP_QSTR_core1_refused, mp_obj_new_int_from_uint(core1_refused));
    put(d, MP_QSTR_notices_dropped, pair(notices_dropped, zeniba_sv_notices_dropped()));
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
