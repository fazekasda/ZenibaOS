/* The interrupt of the access point's guard, played by chip.h. */
#ifndef ZENIBA_CTF_RADIO_HARDWARE_IRQ_H
#define ZENIBA_CTF_RADIO_HARDWARE_IRQ_H
#include <stdbool.h>
#include <stdint.h>
#define TIMER1_IRQ_0 4u
#define PICO_HIGHEST_IRQ_PRIORITY 0x00
typedef void (*irq_handler_t)(void);
void irq_clear(unsigned int num);
void irq_set_exclusive_handler(unsigned int num, irq_handler_t handler);
void irq_set_priority(unsigned int num, uint8_t priority);
void irq_set_enabled(unsigned int num, bool enabled);
#endif
