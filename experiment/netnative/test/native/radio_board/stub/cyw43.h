// Host stub of the pinned CYW43 driver header. The board port and the station
// and access point headers only name the type; the test fakes every call.
#ifndef RADIO_BOARD_TEST_CYW43_STUB_H
#define RADIO_BOARD_TEST_CYW43_STUB_H

#include <stdbool.h>

typedef struct cyw43_t {
    int unused;
} cyw43_t;

// The Pico SDK header pico/time.h, which the badge build reaches through cyw43.h,
// has a function of this name. A file with its own one does not compile (CTF12).
bool time_reached(unsigned long long t);

#endif
