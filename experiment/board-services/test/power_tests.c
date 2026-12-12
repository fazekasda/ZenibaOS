// SPDX-License-Identifier: Apache-2.0
//
// Host tests of the power service: the device-independent arithmetic in
// src/power_calc.c against the vendor formulas, and src/power.c compiled in
// here against the mock SDK headers in test/mock_power (ADC, GPIO, PWM).
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#include "../src/power.c"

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

#define PINS 48u
adc_mock_hw_t adc_mock_hw;
bool pwm_mock_enabled[PWM_MOCK_SLICES];
uint16_t pwm_mock_level[PWM_MOCK_SLICES][2];
unsigned pwm_mock_inits;

static int pin_func[PINS];
static bool pin_out[PINS], pin_level[PINS], pin_pulls[PINS], pin_input[PINS];
static unsigned pin_touches[PINS]; // calls that changed a pin's configuration
static unsigned adc_inits, adc_conversions;
static uint16_t adc_value[9];
static int adc_last_channel = -1;       // what the sample capacitor last held
static unsigned adc_steal_at;           // conversion number at which "core 1" selects another channel
static unsigned adc_err_at;             // conversion number that reports ERR
static int irq_depth;

void adc_init(void) {
    adc_inits++;
    adc_mock_hw.cs = ADC_CS_EN_BITS;
}
void adc_gpio_init(unsigned gpio) {
    CHECK(gpio >= 40 && gpio <= 47);
    pin_func[gpio] = GPIO_FUNC_NULL;
    pin_pulls[gpio] = false;
    pin_input[gpio] = false;
    pin_touches[gpio]++;
}
uint16_t adc_read(void) {
    CHECK(irq_depth == 1); // select and conversion with interrupts masked
    CHECK(adc_mock_hw.cs & ADC_CS_EN_BITS);
    adc_conversions++;
    unsigned ch = adc_get_selected_input();
    // The first conversion after a switch still carries the old channel.
    uint16_t v = adc_last_channel >= 0 && (unsigned)adc_last_channel != ch ? adc_value[adc_last_channel]
                                                                           : adc_value[ch];
    adc_last_channel = (int)ch;
    if (adc_steal_at && adc_conversions == adc_steal_at) {
        adc_select_input(ch == 4 ? 5 : 4);
    }
    if (adc_err_at && adc_conversions == adc_err_at) {
        adc_mock_hw.cs |= ADC_CS_ERR_BITS;
    } else {
        adc_mock_hw.cs &= ~ADC_CS_ERR_BITS;
    }
    return v;
}

void gpio_init(unsigned pin) {
    pin_func[pin] = GPIO_FUNC_SIO;
    pin_out[pin] = false;
    pin_level[pin] = false;
    pin_input[pin] = true;
    pin_touches[pin]++;
}
void gpio_set_dir(unsigned pin, bool out) {
    pin_out[pin] = out;
    pin_touches[pin]++;
}
void gpio_put(unsigned pin, bool high) { pin_level[pin] = high; }
bool gpio_get(unsigned pin) { return pin_level[pin]; }
void gpio_disable_pulls(unsigned pin) {
    pin_pulls[pin] = false;
    pin_touches[pin]++;
}
void gpio_set_function(unsigned pin, int function) {
    pin_func[pin] = function;
    pin_input[pin] = true;
    pin_touches[pin]++;
}
int gpio_get_function(unsigned pin) { return pin_func[pin]; }

uint32_t save_and_disable_interrupts(void) {
    irq_depth++;
    return 0;
}
void restore_interrupts(uint32_t status) {
    (void)status;
    irq_depth--;
}

// The state the vendor powman constructor leaves before main(): CL0-CL3
// SIO outputs driven low, VBUS_DETECT a pull-less SIO input, the backlight
// slice running, the ADC never enabled.
static void boot(void) {
    for (unsigned p = 0; p < PINS; p++) {
        pin_func[p] = GPIO_FUNC_NULL;
        pin_out[p] = pin_level[p] = pin_pulls[p] = pin_input[p] = false;
        pin_touches[p] = 0;
    }
    for (unsigned p = 0; p < 4; p++) {
        pin_func[p] = GPIO_FUNC_SIO;
        pin_out[p] = true;
    }
    pin_func[ZB_PIN_VBUS_DETECT] = GPIO_FUNC_SIO;
    pin_input[ZB_PIN_VBUS_DETECT] = true;
    for (unsigned s = 0; s < PWM_MOCK_SLICES; s++) {
        pwm_mock_enabled[s] = false;
        pwm_mock_level[s][0] = pwm_mock_level[s][1] = 0;
    }
    pwm_mock_enabled[5] = true; // backlight, GPIO26
    pwm_mock_level[5][0] = 40000;
    pwm_mock_inits = 0;
    adc_mock_hw.cs = adc_mock_hw.fcs = 0;
    adc_inits = adc_conversions = 0;
    adc_last_channel = -1;
    adc_steal_at = adc_err_at = 0;
    lights_pwm = false;
    memset(lights, 0, sizeof lights);
}

static bool lights_are_off(void) {
    for (unsigned p = 0; p < 4; p++) {
        if (pin_func[p] != GPIO_FUNC_SIO || !pin_out[p] || pin_level[p]) {
            return false;
        }
    }
    return !pwm_mock_enabled[0] && !pwm_mock_enabled[1];
}

static unsigned light_pin_touches(void) {
    return pin_touches[0] + pin_touches[1] + pin_touches[2] + pin_touches[3];
}

// ---- device-independent arithmetic ----

// The vendor badge.battery_level(), tufty2350 v3.1.1.
static int stock_percent(double v) {
    double p = round(123.0 - 123.0 / pow(1.0 + pow(v / 3.2, 80.0), 0.165));
    return p < 0 ? 0 : p > 100 ? 100 : (int)p;
}

static void test_percent_curve(void) {
    int worst = 0;
    uint8_t prev = 0;
    for (unsigned mv = 2500; mv <= 4500; mv++) {
        uint8_t p = zb_battery_percent((uint16_t)mv);
        int d = abs((int)p - stock_percent(mv / 1000.0));
        worst = d > worst ? d : worst;
        CHECK(p >= prev); // never decreases with voltage
        prev = p;
    }
    CHECK(worst <= 1);
    CHECK(zb_battery_percent(0) == 0);
    CHECK(zb_battery_percent(3050) == 0);
    CHECK(zb_battery_percent(3500) == 85);
    CHECK(zb_battery_percent(3640) == 100);
    CHECK(zb_battery_percent(4200) == 100);
    CHECK(zb_battery_percent(0xffff) == 100);
}

static void test_battery_mv(void) {
    CHECK(zb_battery_mv(1365, 1365) == 2200);
    CHECK(zb_battery_mv(2 * 1365, 1365) == 4400);
    CHECK(zb_battery_mv(100, 0) == 0);
    CHECK(zb_battery_mv(0, 1365) == 0);
    CHECK(zb_battery_mv(0xffffffffu, 1) == 0xffff);
    // The vendor badge.battery_voltage() on read_u16() means, for 12-bit
    // means scaled the way machine.ADC scales them, within 1 mV + rounding.
    uint32_t r = 0x2350u;
    for (int i = 0; i < 10000; i++) {
        r ^= r << 13, r ^= r >> 17, r ^= r << 5;
        uint16_t vbat = (uint16_t)(1500u + r % 1200u), ref = (uint16_t)(ZB_REF_RAW_MIN + (r >> 12) % 801u);
        double stock = zb_adc_u16(vbat) * (3.3 / 65536) * 2 / (zb_adc_u16(ref) * (3.3 / 65536)) * 1.1;
        double ours = zb_battery_mv(vbat * ZB_ADC_SAMPLES, ref * ZB_ADC_SAMPLES) / 1000.0;
        CHECK(fabs(stock - ours) <= 0.0015);
    }
    CHECK(!zb_ref_plausible(0));
    CHECK(!zb_ref_plausible(ZB_REF_RAW_MIN - 1));
    CHECK(zb_ref_plausible(ZB_REF_RAW_MIN));
    CHECK(zb_ref_plausible(1365));
    CHECK(zb_ref_plausible(ZB_REF_RAW_MAX));
    CHECK(!zb_ref_plausible(ZB_REF_RAW_MAX + 1));
}

static void test_adc_scale_and_duty(void) {
    // machine.ADC.read_u16(): raw << 4 | raw >> 8.
    CHECK(zb_adc_u16(0) == 0);
    CHECK(zb_adc_u16(4095) == 65535);
    CHECK(zb_adc_u16(2048) == 32776);
    CHECK(zb_adc_u16(0x1fff) == 65535); // only 12 bits count
    CHECK(zb_lights_duty(0) == 0);
    CHECK(zb_lights_duty(1) == 1);
    CHECK(zb_lights_duty(128) == 16513);
    CHECK(zb_lights_duty(255) == 65535);
    for (unsigned l = 1; l < 256; l++) {
        CHECK(zb_lights_duty((uint8_t)l) > zb_lights_duty((uint8_t)(l - 1)));
    }
}

// ---- src/power.c ----

static void test_lights(void) {
    boot();
    uint8_t got[4] = {9, 9, 9, 9};
    zb_lights_get(got);
    CHECK(got[0] == 0 && got[1] == 0 && got[2] == 0 && got[3] == 0);
    // A cold boot: init() calls reset, which leaves every pin alone.
    zb_lights_reset();
    CHECK(light_pin_touches() == 0);
    CHECK(lights_are_off());
    CHECK(pwm_mock_inits == 0);

    const uint8_t on[4] = {255, 0, 128, 1};
    zb_lights_set(on);
    for (unsigned p = 0; p < 4; p++) {
        CHECK(pin_func[p] == GPIO_FUNC_PWM);
    }
    CHECK(pwm_mock_enabled[0] && pwm_mock_enabled[1]);
    CHECK(pwm_mock_level[0][0] == 65535 && pwm_mock_level[0][1] == 0);
    CHECK(pwm_mock_level[1][0] == zb_lights_duty(128) && pwm_mock_level[1][1] == 1);
    zb_lights_get(got);
    CHECK(memcmp(got, on, 4) == 0);
    // The backlight's slice is not the lights' business.
    CHECK(pwm_mock_enabled[5] && pwm_mock_level[5][0] == 40000);

    // A change while on adjusts levels and starts nothing again.
    const uint8_t dim[4] = {10, 10, 10, 10};
    zb_lights_set(dim);
    CHECK(pwm_mock_inits == 2);
    CHECK(pwm_mock_level[0][0] == zb_lights_duty(10) && pwm_mock_level[1][1] == zb_lights_duty(10));

    // All zero is off: SIO outputs low, slices stopped.
    const uint8_t zero[4] = {0};
    zb_lights_set(zero);
    CHECK(lights_are_off());
    zb_lights_get(got);
    CHECK(got[0] == 0 && got[1] == 0 && got[2] == 0 && got[3] == 0);
    CHECK(pwm_mock_enabled[5]);

    // A soft reset stops every slice; each light keeps whatever its output
    // was. init() turns them off.
    zb_lights_set(on);
    for (unsigned s = 0; s < PWM_MOCK_SLICES; s++) {
        pwm_mock_enabled[s] = false;
    }
    zb_lights_reset();
    CHECK(lights_are_off());
    zb_lights_get(got);
    CHECK(got[0] == 0 && got[2] == 0);

    // A pin something else left on PWM (machine.PWM on CL2) is off too.
    boot();
    pin_func[2] = GPIO_FUNC_PWM;
    zb_lights_reset();
    CHECK(lights_are_off());
}

static void test_usb(void) {
    boot();
    pin_level[ZB_PIN_VBUS_DETECT] = true;
    CHECK(zb_power_usb());
    CHECK(pin_touches[ZB_PIN_VBUS_DETECT] == 0);
    pin_level[ZB_PIN_VBUS_DETECT] = false;
    CHECK(!zb_power_usb());
    // Taken over by another function: back to the vendor input.
    pin_func[ZB_PIN_VBUS_DETECT] = GPIO_FUNC_PWM;
    pin_pulls[ZB_PIN_VBUS_DETECT] = true;
    CHECK(!zb_power_usb());
    CHECK(pin_func[ZB_PIN_VBUS_DETECT] == GPIO_FUNC_SIO && !pin_out[ZB_PIN_VBUS_DETECT]);
    CHECK(!pin_pulls[ZB_PIN_VBUS_DETECT] && pin_input[ZB_PIN_VBUS_DETECT]);
}

static void test_light_sensor(void) {
    boot();
    adc_value[ZB_ADC_CH_VBAT] = 4000;
    adc_value[ZB_ADC_CH_LIGHT] = 700;
    adc_select_input(ZB_ADC_CH_VBAT);
    adc_last_channel = ZB_ADC_CH_VBAT;
    uint16_t out = 0;
    CHECK(zb_power_light(&out) == ZB_SENSE_OK);
    CHECK(adc_inits == 1); // enabled because nobody had
    CHECK(adc_conversions == ZB_ADC_DISCARD + ZB_ADC_SAMPLES);
    CHECK(out == zb_adc_u16(700)); // the stale first conversion was discarded
    CHECK(adc_get_selected_input() == ZB_ADC_CH_VBAT); // previous channel back
    CHECK(pin_func[ZB_PIN_LIGHT_SENSE] == GPIO_FUNC_NULL && !pin_input[ZB_PIN_LIGHT_SENSE]);
    CHECK(irq_depth == 0);
    // Enabled already (machine.ADC did it): not reset again.
    CHECK(zb_power_light(&out) == ZB_SENSE_OK);
    CHECK(adc_inits == 1);
}

static void test_battery(void) {
    boot();
    adc_value[ZB_ADC_CH_VBAT] = 2420; // 1.95 V at the pin of a 3.3 V supply
    adc_value[ZB_ADC_CH_1V1] = 1365;
    zb_battery_t b = {0};
    CHECK(zb_power_battery(&b) == ZB_SENSE_OK);
    CHECK(b.vbat_raw == 2420 && b.ref_raw == 1365);
    CHECK(b.millivolts == 3900);
    CHECK(b.percent == 100);
    CHECK(adc_conversions == 2 * (ZB_ADC_DISCARD + ZB_ADC_SAMPLES));
    CHECK(pin_func[ZB_PIN_VBAT_SENSE] == GPIO_FUNC_NULL && pin_func[ZB_PIN_SENSE_1V1] == GPIO_FUNC_NULL);
    // A lower supply raises both readings; the ratio holds the voltage.
    adc_value[ZB_ADC_CH_VBAT] = 2662;
    adc_value[ZB_ADC_CH_1V1] = 1502;
    CHECK(zb_power_battery(&b) == ZB_SENSE_OK);
    CHECK(b.millivolts >= 3895 && b.millivolts <= 3905);
    adc_value[ZB_ADC_CH_VBAT] = 1985; // 3.2 V
    adc_value[ZB_ADC_CH_1V1] = 1365;
    CHECK(zb_power_battery(&b) == ZB_SENSE_OK);
    CHECK(b.millivolts == 3199 && b.percent == 13);
    // An implausible reference: the raws, no voltage.
    adc_value[ZB_ADC_CH_1V1] = 0;
    CHECK(zb_power_battery(&b) == ZB_SENSE_ERROR);
    CHECK(b.millivolts == 0 && b.ref_raw == 0 && b.vbat_raw == 1985);
    adc_value[ZB_ADC_CH_1V1] = 4095;
    CHECK(zb_power_battery(&b) == ZB_SENSE_ERROR);
}

static void test_adc_shared(void) {
    zb_battery_t b = {0};
    uint16_t out = 0;
    adc_value[ZB_ADC_CH_VBAT] = 2420;
    adc_value[ZB_ADC_CH_1V1] = 1365;
    // Free running, round robin or FIFO: refused before any change.
    const uint32_t busy_cs[] = {ADC_CS_START_MANY_BITS, 0x5u << 16};
    for (unsigned i = 0; i < 2; i++) {
        boot();
        adc_mock_hw.cs = ADC_CS_EN_BITS | busy_cs[i] | (4u << ADC_CS_AINSEL_LSB);
        CHECK(zb_power_light(&out) == ZB_SENSE_BUSY);
        CHECK(zb_power_battery(&b) == ZB_SENSE_BUSY);
        CHECK(adc_conversions == 0 && adc_inits == 0);
        CHECK(adc_get_selected_input() == 4);
        CHECK(pin_touches[ZB_PIN_LIGHT_SENSE] == 0);
    }
    boot();
    adc_mock_hw.cs = ADC_CS_EN_BITS;
    adc_mock_hw.fcs = ADC_FCS_EN_BITS;
    CHECK(zb_power_light(&out) == ZB_SENSE_BUSY);
    CHECK(adc_conversions == 0);

    // Another core selects a channel during a conversion: no value from the
    // wrong channel, and the channel found before the call is put back.
    boot();
    adc_mock_hw.cs = ADC_CS_EN_BITS | (1u << ADC_CS_AINSEL_LSB);
    adc_steal_at = 4;
    out = 1234;
    CHECK(zb_power_light(&out) == ZB_SENSE_BUSY);
    CHECK(out == 1234);
    CHECK(adc_conversions == 4);
    CHECK(adc_get_selected_input() == 1);
    boot();
    adc_steal_at = ZB_ADC_DISCARD + ZB_ADC_SAMPLES + 2; // during SENSE_1V1
    CHECK(zb_power_battery(&b) == ZB_SENSE_BUSY);

    // A conversion error.
    boot();
    adc_err_at = 3;
    CHECK(zb_power_light(&out) == ZB_SENSE_ERROR);
    CHECK(irq_depth == 0);
}

int main(void) {
    test_percent_curve();
    test_battery_mv();
    test_adc_scale_and_duty();
    test_lights();
    test_usb();
    test_light_sensor();
    test_battery();
    test_adc_shared();
    printf("power host tests: %d checks, %d failed\n", checks, failures);
    return failures ? 1 : 0;
}
