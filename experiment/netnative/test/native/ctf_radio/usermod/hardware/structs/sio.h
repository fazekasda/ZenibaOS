/* The two registers that drive a pin low, as plain memory (chip.h). */
#ifndef ZENIBA_CTF_RADIO_HARDWARE_STRUCTS_SIO_H
#define ZENIBA_CTF_RADIO_HARDWARE_STRUCTS_SIO_H
#include <stdint.h>
typedef struct {
    volatile uint32_t gpio_clr, gpio_hi_clr;
} ctr_sio_t;
extern ctr_sio_t ctr_sio;
#define sio_hw (&ctr_sio)
#endif
