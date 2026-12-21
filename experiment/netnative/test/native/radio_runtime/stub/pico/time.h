// Host stub of the pico-sdk clock calls the runtime uses (N88 test).
#ifndef RADIO_RUNTIME_TEST_PICO_TIME_H
#define RADIO_RUNTIME_TEST_PICO_TIME_H

#include <stdint.h>

typedef struct {
    uint64_t us;
} absolute_time_t;

absolute_time_t get_absolute_time(void);
uint32_t to_ms_since_boot(absolute_time_t t);

#endif
