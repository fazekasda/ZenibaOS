// SPDX-License-Identifier: Apache-2.0
//
// Host test of firmware/runtime/zeniba_net_cover.c, the watchdog cover of the
// native network shutdown, over the plain-memory registers of fakehw/.
//
// Arm, step and disarm; nesting and a second disarm; a watchdog someone else
// armed before (a guest's machine.WDT with a longer and a shorter deadline, a
// pending watchdog_reboot(), a ROM reboot's vector magic) is put back with
// its own deadline; and the boot side: a hang is reported once and only after
// a watchdog timeout that the cover armed, never after a power-on, a RUN pin
// reset, an intentional reboot or a damaged record, and the record is cleared
// on every boot. The boot cases run in child processes, and every simulated
// reset starts the module's RAM over (znc_fake_reboot), as on the chip.

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#include "znc_fake_hw.h"
#include "zeniba_net_cover.h"

#define NON_REBOOT_MAGIC 0x6ab73121u
#define VECTOR_MAGIC 0xb007c0d3u
#define RESET_CTRL 0x07000000u // the three pause bits are set from reset
#define COVER_US (ZNC_COVER_MS * 1000u)

static int failures;
static int checks;

static void check(int ok, const char *what) {
    checks++;
    if (!ok) {
        failures++;
        printf("FAIL %s\n", what);
    }
}

static void power_on(void) {
    memset(&znc_fake_watchdog, 0, sizeof znc_fake_watchdog);
    memset(&znc_fake_psm, 0, sizeof znc_fake_psm);
    memset(&znc_fake_powman, 0, sizeof znc_fake_powman);
    znc_fake_watchdog.ctrl = RESET_CTRL;
    znc_fake_now_us = 1000;
    znc_fake_reboot();
}

static int enabled(void) {
    return (znc_fake_watchdog.ctrl & WATCHDOG_CTRL_ENABLE_BITS) != 0;
}

static int record_valid(uint32_t step) {
    uint32_t r = znc_fake_watchdog.scratch[0];
    return (r & 0xffff0000u) == 0x5a3c0000u && (r & 0xffu) == step &&
           znc_fake_watchdog.scratch[1] == (~r ^ 0x9e3779b9u);
}

// A guest's machine.WDT: watchdog_enable() with the time it has left.
static void guest_wdt(uint32_t remaining_us) {
    znc_fake_watchdog.scratch[4] = NON_REBOOT_MAGIC;
    znc_fake_watchdog.ctrl = WATCHDOG_CTRL_ENABLE_BITS | remaining_us;
}

static void case_arm_disarm(void) {
    power_on();
    znc_fake_watchdog.scratch[4] = 0;
    check(!znc_armed(), "arm_disarm: not armed at boot");
    znc_arm(ZNC_CALLER_SHUTDOWN);
    check(znc_armed(), "arm_disarm: armed");
    check(enabled(), "arm_disarm: watchdog enabled");
    check(znc_fake_watchdog.load == COVER_US, "arm_disarm: loaded with ZNC_COVER_MS");
    check((znc_fake_watchdog.ctrl & RESET_CTRL) == 0, "arm_disarm: debug pauses cleared, as watchdog_reboot() does");
    check(znc_fake_psm.wdsel == (PSM_WDSEL_BITS & ~(PSM_WDSEL_ROSC_BITS | PSM_WDSEL_XOSC_BITS)),
        "arm_disarm: every PSM stage but the oscillators reset, as watchdog_enable() selects");
    check(znc_fake_watchdog.scratch[4] == NON_REBOOT_MAGIC, "arm_disarm: scratch 4 holds the SDK non-reboot magic");
    check(record_valid(ZNC_STEP_ARMED), "arm_disarm: record armed with its check word");
    check(((znc_fake_watchdog.scratch[0] >> 8) & 0xfu) == ZNC_CALLER_SHUTDOWN, "arm_disarm: record names the caller");
    check((znc_fake_watchdog.scratch[0] & 0x1000u) == 0, "arm_disarm: no earlier deadline");
    znc_step(ZNC_STEP_LEAVE);
    check(record_valid(ZNC_STEP_LEAVE), "arm_disarm: step recorded");
    check(znc_fake_watchdog.load == COVER_US, "arm_disarm: a step does not feed the watchdog");
    znc_disarm();
    check(!znc_armed(), "arm_disarm: disarmed");
    check(!enabled(), "arm_disarm: watchdog off again");
    check(znc_fake_watchdog.scratch[0] == 0 && znc_fake_watchdog.scratch[1] == 0, "arm_disarm: record cleared");
    check(znc_fake_watchdog.scratch[4] == 0, "arm_disarm: scratch 4 put back");
    check((znc_fake_watchdog.ctrl & RESET_CTRL) == RESET_CTRL, "arm_disarm: debug pauses put back");
    // A second shutdown while nothing runs, and a stray disarm.
    znc_disarm();
    znc_step(ZNC_STEP_WIPE);
    check(!enabled() && znc_fake_watchdog.scratch[0] == 0, "arm_disarm: disarm and step without a cover change nothing");
    znc_arm(ZNC_CALLER_SHUTDOWN);
    znc_disarm();
    check(!znc_armed() && !enabled() && znc_fake_watchdog.scratch[0] == 0, "arm_disarm: an empty second shutdown is harmless");
}

static void case_nesting(void) {
    power_on();
    znc_arm(ZNC_CALLER_SOFT_RESET);
    znc_step(ZNC_STEP_NET_LIFE);
    znc_fake_watchdog.load = 4242; // what the chip would count down from by now
    znc_arm(ZNC_CALLER_VM_END);
    check(znc_fake_watchdog.load == 4242, "nesting: an inner arm does not reload");
    check(((znc_fake_watchdog.scratch[0] >> 8) & 0xfu) == ZNC_CALLER_SOFT_RESET, "nesting: the outer caller stays");
    znc_step(ZNC_STEP_SOCKETS);
    znc_disarm();
    check(znc_armed() && enabled(), "nesting: the inner disarm keeps the cover");
    check(record_valid(ZNC_STEP_SOCKETS), "nesting: the record stays after the inner disarm");
    znc_step(ZNC_STEP_ZNET);
    znc_disarm();
    check(!znc_armed() && !enabled() && znc_fake_watchdog.scratch[0] == 0, "nesting: the outer disarm ends it");
}

static void case_restore_longer(void) {
    power_on();
    guest_wdt(15000000u);
    znc_arm(ZNC_CALLER_SHUTDOWN);
    check(znc_fake_watchdog.load == COVER_US, "restore_longer: the shorter cover is loaded");
    check((znc_fake_watchdog.scratch[0] & 0x1000u) == 0, "restore_longer: no earlier deadline");
    znc_fake_now_us += 2000000u;
    znc_disarm();
    check(enabled(), "restore_longer: the guest watchdog stays enabled");
    check(znc_fake_watchdog.load == 13000000u, "restore_longer: it continues with the time it had left");
    check(znc_fake_watchdog.scratch[4] == NON_REBOOT_MAGIC, "restore_longer: its scratch 4 is kept");
}

static void case_restore_shorter(void) {
    power_on();
    guest_wdt(1000000u);
    znc_fake_watchdog.ctrl |= WATCHDOG_CTRL_PAUSE_DBG0_BITS;
    znc_arm(ZNC_CALLER_SHUTDOWN);
    check(znc_fake_watchdog.load == 1000000u, "restore_shorter: the guest's earlier deadline is kept");
    check((znc_fake_watchdog.scratch[0] & 0x1000u) != 0, "restore_shorter: the record says so");
    znc_fake_now_us += 300000u;
    znc_disarm();
    check(enabled() && znc_fake_watchdog.load == 700000u, "restore_shorter: enabled with the rest of its time");
    check((znc_fake_watchdog.ctrl & RESET_CTRL) == WATCHDOG_CTRL_PAUSE_DBG0_BITS, "restore_shorter: its debug pause is put back");
}

static void case_restore_reboot(void) {
    power_on();
    // watchdog_reboot(0, SRAM_END, 50) is on its way.
    znc_fake_watchdog.scratch[4] = 0;
    znc_fake_watchdog.ctrl = WATCHDOG_CTRL_ENABLE_BITS | 50000u;
    znc_arm(ZNC_CALLER_SHUTDOWN);
    check(znc_fake_watchdog.load == 50000u, "restore_reboot: the pending reboot keeps its deadline");
    znc_disarm();
    check(enabled() && znc_fake_watchdog.scratch[4] == 0, "restore_reboot: still pending, still a regular reboot");

    power_on();
    // A ROM reboot left its vector magic: the cover's own reset must not
    // follow it into BOOTSEL.
    znc_fake_watchdog.scratch[4] = VECTOR_MAGIC;
    znc_arm(ZNC_CALLER_SOFT_RESET);
    check(znc_fake_watchdog.scratch[4] == NON_REBOOT_MAGIC, "restore_reboot: the cover replaces a vector magic");
    znc_disarm();
    check(znc_fake_watchdog.scratch[4] == VECTOR_MAGIC, "restore_reboot: and puts it back after");
}

// One boot after the registers the test left: znc_boot() in a child, which
// prints its own failures. Returns the child's failure count.
typedef void (*boot_case_t)(void);

static int run_boot(const char *name, boot_case_t f) {
    fflush(stdout);
    pid_t pid = fork();
    if (pid == 0) {
        failures = 0;
        f();
        fflush(stdout);
        _exit(failures > 255 ? 255 : failures);
    }
    int status = 0;
    if (pid < 0 || waitpid(pid, &status, 0) != pid || !WIFEXITED(status)) {
        printf("FAIL %s: boot child\n", name);
        return 1;
    }
    return WEXITSTATUS(status);
}

// A covered shutdown hung at step leave; the watchdog timer reset the chip.
static void hung(uint8_t caller, uint8_t step) {
    power_on();
    znc_fake_watchdog.scratch[4] = 0;
    znc_arm(caller);
    znc_step(step);
    znc_fake_watchdog.reason = WATCHDOG_REASON_TIMER_BITS;
    znc_fake_watchdog.ctrl = RESET_CTRL;
}

static void boot_hang(void) {
    hung(ZNC_CALLER_SOFT_RESET, ZNC_STEP_LEAVE);
    znc_fake_powman.chip_reset = POWMAN_CHIP_RESET_DOUBLE_TAP_BITS;
    znc_boot();
    uint8_t caller = 0, step = 0;
    bool earlier = true;
    check(znc_report(&caller, &step, &earlier), "boot_hang: the hang is reported");
    check(caller == ZNC_CALLER_SOFT_RESET && step == ZNC_STEP_LEAVE && !earlier, "boot_hang: caller and step");
    check(strcmp(znc_caller_name(caller), "soft reset") == 0 && strcmp(znc_step_name(step), "leave") == 0,
        "boot_hang: names");
    check(znc_fake_watchdog.scratch[0] == 0 && znc_fake_watchdog.scratch[1] == 0, "boot_hang: record cleared");
    check((znc_fake_powman.chip_reset & POWMAN_CHIP_RESET_DOUBLE_TAP_BITS) == 0,
        "boot_hang: double-tap flag cleared, so the board boots ZenibaOS, not USB disk mode");
    // The record is gone; a second read in the same boot changes nothing.
    znc_fake_watchdog.scratch[0] = 0x5a3c0109u;
    znc_fake_watchdog.scratch[1] = ~0x5a3c0109u ^ 0x9e3779b9u;
    znc_boot();
    check(znc_report(&caller, &step, &earlier) && step == ZNC_STEP_LEAVE, "boot_hang: read once per boot");
    check(znc_fake_watchdog.scratch[0] == 0x5a3c0109u, "boot_hang: a second call touches nothing");
}

static void boot_next(void) {
    // The boot after a reported one: the record was cleared then.
    hung(ZNC_CALLER_SHUTDOWN, ZNC_STEP_SCAN);
    znc_fake_watchdog.scratch[0] = znc_fake_watchdog.scratch[1] = 0;
    znc_boot();
    uint8_t caller, step;
    bool earlier;
    check(!znc_report(&caller, &step, &earlier), "boot_next: reported once, not again");
}

static void boot_earlier(void) {
    power_on();
    guest_wdt(500000u);
    znc_arm(ZNC_CALLER_SHUTDOWN);
    znc_step(ZNC_STEP_WIPE);
    znc_fake_watchdog.reason = WATCHDOG_REASON_TIMER_BITS;
    znc_boot();
    uint8_t caller, step;
    bool earlier = false;
    check(znc_report(&caller, &step, &earlier) && caller == ZNC_CALLER_SHUTDOWN && step == ZNC_STEP_WIPE && earlier,
        "boot_earlier: reported with the other watchdog's deadline");
}

static void expect_none(const char *what) {
    znc_boot();
    uint8_t caller, step;
    bool earlier;
    char name[96];
    snprintf(name, sizeof name, "%s: not reported", what);
    check(!znc_report(&caller, &step, &earlier), name);
    snprintf(name, sizeof name, "%s: record cleared", what);
    check(znc_fake_watchdog.scratch[0] == 0 && znc_fake_watchdog.scratch[1] == 0, name);
}

static void boot_power_on(void) {
    power_on();
    expect_none("boot_power_on");
}

static void boot_por_with_record(void) {
    hung(ZNC_CALLER_SOFT_RESET, ZNC_STEP_LEAVE);
    znc_fake_powman.chip_reset = POWMAN_CHIP_RESET_HAD_POR_BITS;
    expect_none("boot_por_with_record");
}

static void boot_run_pin(void) {
    // RESET pressed while the shutdown hung, before the watchdog fired.
    hung(ZNC_CALLER_SOFT_RESET, ZNC_STEP_LEAVE);
    znc_fake_powman.chip_reset = POWMAN_CHIP_RESET_HAD_RUN_LOW_BITS | POWMAN_CHIP_RESET_DOUBLE_TAP_BITS;
    expect_none("boot_run_pin");
    check((znc_fake_powman.chip_reset & POWMAN_CHIP_RESET_DOUBLE_TAP_BITS) != 0,
        "boot_run_pin: the double-tap flag is left to the board");
}

static void boot_no_timer(void) {
    hung(ZNC_CALLER_SOFT_RESET, ZNC_STEP_LEAVE);
    znc_fake_watchdog.reason = 0;
    expect_none("boot_no_timer");
}

static void boot_intentional(void) {
    // The USB disk eject or machine.reset(): watchdog_reboot(0, ...) sets
    // scratch 4 to 0 after a cover left a stale record.
    hung(ZNC_CALLER_SHUTDOWN, ZNC_STEP_LEAVE);
    znc_fake_watchdog.scratch[4] = 0;
    expect_none("boot_intentional");

    hung(ZNC_CALLER_SHUTDOWN, ZNC_STEP_LEAVE);
    znc_fake_watchdog.scratch[4] = VECTOR_MAGIC;
    expect_none("boot_rom_reboot");
}

static void boot_damaged(void) {
    hung(ZNC_CALLER_SHUTDOWN, ZNC_STEP_LEAVE);
    znc_fake_watchdog.scratch[1] ^= 1u;
    expect_none("boot_bad_check");

    hung(ZNC_CALLER_SHUTDOWN, ZNC_STEP_LEAVE);
    znc_fake_watchdog.scratch[0] = 0x12345678u;
    znc_fake_watchdog.scratch[1] = ~0x12345678u ^ 0x9e3779b9u;
    expect_none("boot_bad_magic");

    hung(ZNC_CALLER_SHUTDOWN, ZNC_STEP_LEAVE);
    znc_fake_watchdog.scratch[0] = 0x5a3c0200u | ZNC_STEPS;
    znc_fake_watchdog.scratch[1] = ~znc_fake_watchdog.scratch[0] ^ 0x9e3779b9u;
    expect_none("boot_bad_step");

    hung(ZNC_CALLER_SHUTDOWN, ZNC_STEP_LEAVE);
    znc_fake_watchdog.scratch[0] = 0x5a3c0909u;
    znc_fake_watchdog.scratch[1] = ~znc_fake_watchdog.scratch[0] ^ 0x9e3779b9u;
    expect_none("boot_bad_caller");

    hung(ZNC_CALLER_SHUTDOWN, ZNC_STEP_LEAVE);
    znc_fake_watchdog.scratch[0] = znc_fake_watchdog.scratch[1] = 0;
    expect_none("boot_no_record");
}

static void boot_clean_shutdown(void) {
    // A shutdown that finished, then an unrelated watchdog timeout (a guest's
    // machine.WDT ran out later).
    power_on();
    znc_arm(ZNC_CALLER_SHUTDOWN);
    znc_step(ZNC_STEP_WIPE);
    znc_disarm();
    znc_fake_watchdog.scratch[4] = NON_REBOOT_MAGIC;
    znc_fake_watchdog.reason = WATCHDOG_REASON_TIMER_BITS;
    expect_none("boot_clean_shutdown");
}

int main(void) {
    case_arm_disarm();
    case_nesting();
    case_restore_longer();
    case_restore_shorter();
    case_restore_reboot();
    struct {
        const char *name;
        boot_case_t f;
    } boots[] = {
        {"boot_hang", boot_hang},
        {"boot_next", boot_next},
        {"boot_earlier", boot_earlier},
        {"boot_power_on", boot_power_on},
        {"boot_por_with_record", boot_por_with_record},
        {"boot_run_pin", boot_run_pin},
        {"boot_no_timer", boot_no_timer},
        {"boot_intentional", boot_intentional},
        {"boot_damaged", boot_damaged},
        {"boot_clean_shutdown", boot_clean_shutdown},
    };
    for (size_t i = 0; i < sizeof boots / sizeof boots[0]; i++) {
        int f = run_boot(boots[i].name, boots[i].f);
        checks++;
        if (f != 0) {
            failures++;
            printf("FAIL %s (%d checks)\n", boots[i].name, f);
        } else {
            printf("ok   %s\n", boots[i].name);
        }
    }
    check(strcmp(znc_step_name(ZNC_STEP_TEST_STALL), "test stall") == 0 && strcmp(znc_step_name(200), "?") == 0,
        "step names");
    if (failures != 0) {
        printf("shutdown cover: FAILED %d of %d checks\n", failures, checks);
        return 1;
    }
    printf("shutdown cover: ok (%d checks)\n", checks);
    return 0;
}
