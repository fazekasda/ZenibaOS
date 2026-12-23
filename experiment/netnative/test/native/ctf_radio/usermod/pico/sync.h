/* The Pico SDK locks of the radio runtime. One thread runs this test, so a lock
 * that is taken twice would hang the badge: the test counts it (chip.h). */
#ifndef ZENIBA_CTF_RADIO_PICO_SYNC_H
#define ZENIBA_CTF_RADIO_PICO_SYNC_H
#include <stdbool.h>
#include <stdint.h>
typedef struct {
    bool held;
} spin_lock_t;
typedef struct {
    bool ready, held;
} mutex_t;
int spin_lock_claim_unused(bool required);
spin_lock_t *spin_lock_instance(unsigned int num);
uint32_t spin_lock_blocking(spin_lock_t *lock);
void spin_unlock(spin_lock_t *lock, uint32_t saved);
void mutex_init(mutex_t *m);
void mutex_enter_blocking(mutex_t *m);
void mutex_exit(mutex_t *m);
#endif
