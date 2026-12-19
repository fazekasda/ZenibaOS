// SPDX-License-Identifier: Apache-2.0
//
// Host-port shim for the workflow check. The unix port is built without
// MicroPython threads (the shell fixtures drive both slots on one thread),
// but the production service's Settings serialization names the port's
// mp_thread_mutex_t. A pthread mutex satisfies it with the same semantics
// and no Python-visible thread module is compiled.
#ifndef ZENIBA_SERVICE_WORKFLOW_THREAD_SHIM_H
#define ZENIBA_SERVICE_WORKFLOW_THREAD_SHIM_H

#include <pthread.h>

typedef pthread_mutex_t mp_thread_mutex_t;

static inline void mp_thread_mutex_init(mp_thread_mutex_t *mutex) {
    pthread_mutex_init(mutex, NULL);
}

static inline int mp_thread_mutex_lock(mp_thread_mutex_t *mutex, int wait) {
    (void)wait;
    return pthread_mutex_lock(mutex) == 0 ? 1 : 0;
}

static inline void mp_thread_mutex_unlock(mp_thread_mutex_t *mutex) {
    pthread_mutex_unlock(mutex);
}

#endif
