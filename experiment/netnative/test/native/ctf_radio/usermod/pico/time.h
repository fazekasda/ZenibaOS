/* The Pico SDK clock, from the test's (chip.h). */
#ifndef ZENIBA_CTF_RADIO_PICO_TIME_H
#define ZENIBA_CTF_RADIO_PICO_TIME_H
#include <stdint.h>
typedef uint64_t absolute_time_t;
absolute_time_t get_absolute_time(void);
#define to_us_since_boot(t) (t)
#define to_ms_since_boot(t) ((uint32_t)((t) / 1000u))
#endif
