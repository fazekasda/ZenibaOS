// SPDX-License-Identifier: Apache-2.0
//
// Host tests of what src/display.c owns across a MicroPython soft reset: the
// backlight's PWM slice and the TE interrupt. The file is compiled in here
// against the mock SDK headers in test/mock. Transfers, pixels and timing are
// covered by host_tests.c and on the badge.
#include <stdio.h>

#include "../src/display.c"

static int failures;
static int checks;

#define CHECK(cond)                                                                   \
    do {                                                                              \
        checks++;                                                                     \
        if (!(cond)) {                                                                \
            failures++;                                                               \
            fprintf(stderr, "%s:%d: check failed: %s\n", __FILE__, __LINE__, #cond); \
        }                                                                             \
    } while (0)

// ---- simulated hardware ----

bool pwm_mock_enabled[PWM_MOCK_SLICES];
uint16_t pwm_mock_level[PWM_MOCK_SLICES];
pio_mock_t pio_mock;

static uint32_t now_us;
static uint32_t te_latch;
static uint32_t te_enabled;
static irq_handler_t te_handler;
static unsigned te_registrations;
static uint8_t te_priority;

void gpio_init(uint pin) { (void)pin; }
void gpio_set_dir(uint pin, bool out) { (void)pin, (void)out; }
void gpio_put(uint pin, bool high) { (void)pin, (void)high; }
void gpio_set_function(uint pin, int function) { (void)pin, (void)function; }
uint32_t gpio_get_irq_event_mask(uint pin) { return pin == PIN_TE ? te_latch & te_enabled : 0; }
void gpio_acknowledge_irq(uint pin, uint32_t events) {
    if (pin == PIN_TE) {
        te_latch &= ~events;
    }
}
void gpio_set_irq_enabled(uint pin, uint32_t events, bool enabled) {
    if (pin == PIN_TE) {
        te_enabled = enabled ? te_enabled | events : te_enabled & ~events;
    }
}
static void register_te(uint32_t mask, irq_handler_t handler, uint8_t priority) {
    CHECK(mask == 1u << PIN_TE);
    te_handler = handler;
    te_priority = priority;
    te_registrations++;
}
void gpio_add_raw_irq_handler_masked(uint32_t mask, irq_handler_t handler) {
    register_te(mask, handler, PICO_SHARED_IRQ_HANDLER_DEFAULT_ORDER_PRIORITY);
}
void gpio_add_raw_irq_handler_with_order_priority_masked(uint32_t mask, irq_handler_t handler,
                                                         uint8_t order_priority) {
    register_te(mask, handler, order_priority);
}
void irq_set_enabled(unsigned num, bool enabled) { (void)num, (void)enabled; }
void irq_add_shared_handler(unsigned num, irq_handler_t handler, uint8_t order_priority) {
    (void)num, (void)handler, (void)order_priority;
}
uint32_t time_us_32(void) { return now_us; }
uint32_t save_and_disable_interrupts(void) { return 0; }
void restore_interrupts(uint32_t status) { (void)status; }

// What a soft reset does to this driver: machine_pwm_deinit_all() stops every
// PWM slice and machine_pin_deinit() disables every pin's edge interrupts.
static void soft_reset(void) {
    for (unsigned i = 0; i < PWM_MOCK_SLICES; i++) {
        pwm_mock_enabled[i] = false;
    }
    te_enabled = 0;
}

int main(void) {
    const unsigned slice = pwm_gpio_to_slice_num(PIN_BL);
    CHECK(slice == 5);
    CHECK(zb_display_init() == ZB_DISPLAY_OK);
    const uint16_t boot_level = pwm_mock_level[slice];
    CHECK(pwm_mock_enabled[slice]);
    CHECK(boot_level > BACKLIGHT_MIN);

    // TE shares the bank interrupt with MicroPython's handler, which
    // acknowledges every pin's edges: this one must run first (HF1, HF6).
    CHECK(te_registrations == 1);
    CHECK(te_handler == display_te_irq);
    CHECK(te_priority == PICO_SHARED_IRQ_HANDLER_HIGHEST_ORDER_PRIORITY);

    // HF6: the panel is lit again after a soft reset, at the boot level even
    // if an app had switched it off, and nothing is claimed or registered twice.
    zb_display_set_backlight(0);
    soft_reset();
    CHECK(zb_display_init() == ZB_DISPLAY_OK);
    CHECK(pwm_mock_enabled[slice]);
    CHECK(pwm_mock_level[slice] == boot_level);
    CHECK(te_registrations == 1);

    // A synchronized frame arms TE by itself, so it works after the reset.
    CHECK(zb_display_present(ZB_PRESENT_VSYNC) == ZB_DISPLAY_OK);
    CHECK(te_enabled == GPIO_IRQ_EDGE_RISE);
    te_latch = GPIO_IRQ_EDGE_RISE;
    te_handler();
    CHECK(state == STATE_STREAMING);
    CHECK(te_enabled == 0 && te_latch == 0);
    CHECK(stats.te_waits == 1 && stats.te_timeouts == 0);

    printf("board-services display tests: %d checks, %d failed\n", checks, failures);
    return failures ? 1 : 0;
}
