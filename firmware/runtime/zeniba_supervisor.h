// SPDX-License-Identifier: Apache-2.0
//
// C view of the Rust supervisor (firmware/src/runtime.rs and
// firmware/src/supervisor/abi.rs). Every struct is 16 bytes of integers and
// every function takes and returns integers or pointers to those structs.
// Call the zeniba_sv_* functions from core 0 only, never from an interrupt
// handler, and never while another zeniba_sv_* call is running.
#pragma once

#include <stddef.h>
#include <stdint.h>

#define ZENIBA_SLOT_FOREGROUND 0
#define ZENIBA_SLOT_WORKER 1
#define ZENIBA_REQUESTER_SYSTEM 0xff

#define ZENIBA_COMMAND_LAUNCH 1
#define ZENIBA_COMMAND_EVENT 2
#define ZENIBA_COMMAND_STOP 3

#define ZENIBA_STATUS_CONTINUE 0
#define ZENIBA_STATUS_EXIT 1
#define ZENIBA_STATUS_RAISED 2

#define ZENIBA_OK 0
#define ZENIBA_QUEUED 1
#define ZENIBA_ERR_BUSY (-1)
#define ZENIBA_ERR_DENIED (-2)
#define ZENIBA_ERR_STALE (-3)
#define ZENIBA_ERR_STOPPING (-4)
#define ZENIBA_ERR_FULL (-5)
#define ZENIBA_ERR_UNEXPECTED (-6)
#define ZENIBA_ERR_MALFORMED (-7)
#define ZENIBA_ERR_ARGUMENT (-8)

// Event kinds from 0x8000 up belong to the adapter. The supervisor queues
// them like any other event; system code may not post them. An operation
// event carries a handle from zeniba_ops.h as its argument.
#define ZENIBA_EVENT_ADAPTER_FIRST 0x8000u
#define ZENIBA_EVENT_OPERATION 0x8001u

#define ZENIBA_NOTICE_STARTED 1
#define ZENIBA_NOTICE_STOPPED 2

#define ZENIBA_REASON_NONE 0
#define ZENIBA_REASON_REQUESTED 1
#define ZENIBA_REASON_STOPPED_BY_OWNER 2
#define ZENIBA_REASON_OWNER_STOPPED 3
#define ZENIBA_REASON_REPLACED 4
#define ZENIBA_REASON_EXITED 5
#define ZENIBA_REASON_START_FAILED 6
#define ZENIBA_REASON_RAISED 7

#define ZENIBA_PHASE_FREE 0
#define ZENIBA_PHASE_STARTING 1
#define ZENIBA_PHASE_RUNNING 2
#define ZENIBA_PHASE_HELD 3
#define ZENIBA_PHASE_STOPPING 4

// Rust to C. `seq` identifies the command and the acknowledgement repeats it.
typedef struct zeniba_command {
    uint8_t kind;
    uint8_t slot;
    uint16_t event_kind;
    uint32_t generation;
    uint32_t seq;
    uint32_t arg;
} zeniba_command_t;

// C to Rust. Copy kind, slot, generation and seq from the command.
typedef struct zeniba_ack {
    uint8_t kind;
    uint8_t slot;
    uint8_t status;
    uint8_t reserved;
    uint32_t generation;
    uint32_t seq;
    uint32_t detail;
} zeniba_ack_t;

typedef struct zeniba_notice {
    uint8_t kind;
    uint8_t slot;
    uint8_t reason;
    uint8_t reserved;
    uint32_t generation;
    uint32_t detail;
    uint32_t reserved2;
} zeniba_notice_t;

_Static_assert(sizeof(zeniba_command_t) == 16 && _Alignof(zeniba_command_t) == 4, "command layout");
_Static_assert(offsetof(zeniba_command_t, event_kind) == 2, "command layout");
_Static_assert(offsetof(zeniba_command_t, generation) == 4, "command layout");
_Static_assert(offsetof(zeniba_command_t, seq) == 8, "command layout");
_Static_assert(offsetof(zeniba_command_t, arg) == 12, "command layout");
_Static_assert(sizeof(zeniba_ack_t) == 16 && _Alignof(zeniba_ack_t) == 4, "ack layout");
_Static_assert(offsetof(zeniba_ack_t, status) == 2, "ack layout");
_Static_assert(offsetof(zeniba_ack_t, generation) == 4, "ack layout");
_Static_assert(offsetof(zeniba_ack_t, seq) == 8, "ack layout");
_Static_assert(offsetof(zeniba_ack_t, detail) == 12, "ack layout");
_Static_assert(sizeof(zeniba_notice_t) == 16 && _Alignof(zeniba_notice_t) == 4, "notice layout");
_Static_assert(offsetof(zeniba_notice_t, generation) == 4, "notice layout");
_Static_assert(offsetof(zeniba_notice_t, detail) == 8, "notice layout");

// Bounded error detail carried by ZENIBA_STATUS_RAISED: the exception class in
// bits 31-24 and the innermost traceback line in bits 23-0 (clamped).
#define ZENIBA_ERROR(class_, line) (((uint32_t)(class_) << 24) | ((uint32_t)(line) > 0xffffffu ? 0xffffffu : (uint32_t)(line)))
#define ZENIBA_ERROR_CLASS(detail) ((uint32_t)(detail) >> 24)
#define ZENIBA_ERROR_LINE(detail) ((uint32_t)(detail) & 0xffffffu)

#define ZENIBA_EXC_OTHER 1
#define ZENIBA_EXC_MEMORY 2
#define ZENIBA_EXC_KEYBOARD_INTERRUPT 3
#define ZENIBA_EXC_RUNTIME 4
#define ZENIBA_EXC_TYPE 5
#define ZENIBA_EXC_VALUE 6
#define ZENIBA_EXC_ATTRIBUTE 7
#define ZENIBA_EXC_NAME 8
#define ZENIBA_EXC_IMPORT 9
#define ZENIBA_EXC_OS 10
#define ZENIBA_EXC_LOOKUP 11
#define ZENIBA_EXC_ARITHMETIC 12
#define ZENIBA_EXC_ASSERTION 13
// Adapter failures, reported without running guest code.
#define ZENIBA_EXC_NO_APP 0xf0       // no factory registered for the AppRef
#define ZENIBA_EXC_NO_CONTEXT 0xf1   // event for a slot without a context
#define ZENIBA_EXC_LOCK_HELD 0xf2    // a native lock was held at the call
#define ZENIBA_EXC_WRONG_CORE 0xf3   // dispatcher ran on the wrong core

void zeniba_sv_reset(void);
int32_t zeniba_sv_launch_foreground(uint32_t app, uint32_t *generation);
int32_t zeniba_sv_spawn_worker(uint8_t requester_slot, uint32_t requester_generation, uint32_t app, uint32_t *generation);
int32_t zeniba_sv_stop(uint8_t requester_slot, uint32_t requester_generation, uint8_t slot, uint32_t generation);
int32_t zeniba_sv_post_event(uint8_t slot, uint32_t generation, uint16_t kind, uint32_t arg);
// 1 and *command written, 0 when idle, or ZENIBA_ERR_ARGUMENT.
int32_t zeniba_sv_next_command(uint8_t slot, zeniba_command_t *command);
int32_t zeniba_sv_acknowledge(const zeniba_ack_t *ack);
// 1 and *notice written, or 0.
int32_t zeniba_sv_take_notice(zeniba_notice_t *notice);
uint32_t zeniba_sv_notices_dropped(void);
// Generation of the slot's occupant, or 0 when free.
uint32_t zeniba_sv_occupant(uint8_t slot);
// ZENIBA_PHASE_* of the slot's occupant, or ZENIBA_ERR_ARGUMENT.
int32_t zeniba_sv_phase(uint8_t slot);
// Generation of the foreground that owns the slot's occupant, or 0 when the
// slot is free, the occupant is independent or the slot is out of range.
uint32_t zeniba_sv_owner(uint8_t slot);
// Events queued for the slot's occupant and not yet handed to its
// dispatcher, 0 when the slot is free, or ZENIBA_ERR_ARGUMENT.
int32_t zeniba_sv_queued(uint8_t slot);
// 1 while a launch may still read the app registry: a foreground app is
// queued, or an occupant's Launch is not yet handed out or acknowledged.
// While it is 0 no dispatcher reads the registry (U01).
int32_t zeniba_sv_launch_pending(void);
// Latches a Home press (P08). It takes effect once the foreground has no
// callback outstanding. A full event queue cannot discard it.
void zeniba_sv_press_home(void);
// 1 and *generation written once a Home press has taken effect: the held
// foreground's generation, or 0 if none was live. 0 while nothing is ready.
int32_t zeniba_sv_take_home(uint32_t *generation);
// Clears a Home hold: the held foreground receives its queued events again
// (pause on Home). Returns 1 if a live foreground was resumed, otherwise 0.
int32_t zeniba_sv_resume_foreground(void);
