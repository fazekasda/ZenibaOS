// Host stub of the pinned CYW43 driver header for the N88 runtime test: the
// state object, and the thread lock as calls the test counts.
#ifndef RADIO_RUNTIME_TEST_CYW43_STUB_H
#define RADIO_RUNTIME_TEST_CYW43_STUB_H

typedef struct cyw43_t {
    int unused;
} cyw43_t;

extern cyw43_t cyw43_state;
void cyw43_stub_enter(void);
void cyw43_stub_exit(void);
#define CYW43_THREAD_ENTER cyw43_stub_enter();
#define CYW43_THREAD_EXIT cyw43_stub_exit();

#endif
