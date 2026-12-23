// Host stub of the pico-sdk spin locks and the mutex of the runtime (N88 test). The
// test counts holders and refuses a second take of a held lock.
#ifndef RADIO_RUNTIME_TEST_PICO_SYNC_H
#define RADIO_RUNTIME_TEST_PICO_SYNC_H

#include <stdbool.h>
#include <stdint.h>

#include "multicore.h"

typedef struct spin_lock_t {
    int id;
} spin_lock_t;

int spin_lock_claim_unused(bool required);
spin_lock_t *spin_lock_instance(uint num);
uint32_t spin_lock_blocking(spin_lock_t *lock);
void spin_unlock(spin_lock_t *lock, uint32_t saved);

typedef struct {
    bool ready, held;
} mutex_t;

void mutex_init(mutex_t *m);
void mutex_enter_blocking(mutex_t *m);
void mutex_exit(mutex_t *m);

#endif
