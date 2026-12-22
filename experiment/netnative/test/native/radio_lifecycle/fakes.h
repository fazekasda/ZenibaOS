// SPDX-License-Identifier: Apache-2.0
//
// Shared fakes of the N89 host test: the clock and core of the calling thread,
// the board start, the service table with its asynchronous quiet state, the
// Settings reads, the port lock with the forgets and drops made under it, and an
// event log of the calls that reach the service. fakes.c defines them.

#ifndef RADIO_LIFECYCLE_TEST_FAKES_H
#define RADIO_LIFECYCLE_TEST_FAKES_H

#include <stdint.h>

#include "znet_radio.h"

#define FK_LOG_MAX 64
#define FK_LOG_LEN 48

// Controls, set by a scenario.
extern int fk_claims_fail;      // the runtime's spin lock claim fails
extern int fk_board_rc;         // what znr_radio_board_start returns
extern int fk_board_up_on_fail; // a failing board start still left the service initialised
extern uint32_t fk_trial;       // znx_wifi_trial result (0 none, else a trial)
extern int fk_writing;          // zpv_writing result
extern int fk_quiet_pending;    // service steps still needed before it reports quiet
extern int fk_never_quiet;      // the service never reports quiet (a stuck action)
extern int fk_steps;            // service steps run (counted, not logged)
extern uint64_t fk_step_ms;     // clock advance per service step, in ms
extern int fk_port_locks;       // port lock takes (the lifecycle wipes its pending copy under it)
extern int fk_port_unlocks;     // port lock releases: every scenario must balance them
extern int fk_forgets;          // record forgets (znr_radio_runtime_forget_selection calls)
extern int fk_forgets_unlocked; // of those, the ones made without the port lock held
extern int fk_drops;            // pending copy drops (znr_saved_join_drop calls from outside)
extern int fk_drops_unlocked;   // of those, the ones made without the port lock held

void fk_set_core(unsigned core);          // the calling thread's core
void fk_now(uint64_t ms);                 // the monotonic clock, in ms
void fk_reset(void);                      // clears the log, controls and the bound table
void fk_clear_log(void);                  // clears the log only
const znr_service_t *fk_bound_table(void); // the table a guest reaches, or NULL

// The event log: every service-visible call, in order.
int fk_log_count(void);
const char *fk_log_at(int i);
int fk_log_has(const char *event);

#endif
