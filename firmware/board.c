// SPDX-License-Identifier: Apache-2.0
#include "pico/stdlib.h"

extern void zeniba_main(void);

void zeniba_set_led(bool enabled) {
    gpio_put(ZENIBA_REAR_LED_PIN, enabled);
}

void zeniba_wait_ms(uint32_t duration) {
    sleep_ms(duration);
}

int main(void) {
    gpio_init(ZENIBA_REAR_LED_PIN);
    gpio_set_dir(ZENIBA_REAR_LED_PIN, GPIO_OUT);
    zeniba_main();
}
