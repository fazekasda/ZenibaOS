// SPDX-License-Identifier: Apache-2.0
//
// Host test of firmware/runtime/zeniba_net_cover.c, the watchdog cover of the
// native network shutdown, over the plain-memory registers of fakehw/.
//
// Arm, step and disarm; nesting and a second disarm; a watchdog someone else
// armed before (a guest's machine.WDT with a longer and a shorter deadline, a
// pending watchdog_reboot(), a ROM reboot's vector magic) is put back with
// its own deadline; a guest's words in scratch 0 and 1 (machine.mem_backup)
// are put back; and the boot side: a hang is reported once and only after a
// watchdog timeout that the cover armed, never after a power-on, a RUN pin
// reset, an intentional reboot or a damaged record. A record of ours is
// cleared at boot, a guest's words never. The boot cases run in child
// processes, and every simulated reset starts the module's RAM over
// (znc_fake_reboot), as on the chip. powman's chip_reset is as the chip
// leaves it: a power-on sets HAD_POR, a RESET press HAD_RUN_LOW, and the
// watchdog's reset, which goes through the PSM only, keeps either.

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
#define GUEST0 0x11223344u // what a guest keeps in scratch 0 and 1
#define GUEST1 0x55667788u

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
    znc_fake_chip_reset(ZNC_FAKE_POWER_ON);
    znc_fake_now_us = 1000;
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
    znc_fake_watchdog.load = remaining_us;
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
    check(znc_fake_watchdog.scratch[0] == 0 && znc_fake_watchdog.scratch[1] == 0,
        "arm_disarm: scratch 0 and 1 put back");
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
    check(!znc_armed() && !enabled() && znc_fake_watchdog.scratch[0] == 0 && znc_fake_watchdog.scratch[1] == 0,
        "nesting: the outer disarm ends it");
}

static void case_guest_words(void) {
    // A guest wrote scratch 0 and 1 through machine.mem_backup.
    power_on();
    znc_fake_watchdog.scratch[0] = GUEST0;
    znc_fake_watchdog.scratch[1] = GUEST1;
    znc_arm(ZNC_CALLER_SHUTDOWN);
    check(record_valid(ZNC_STEP_ARMED), "guest_words: the record replaces them while armed");
    znc_step(ZNC_STEP_LEAVE);
    znc_disarm();
    check(znc_fake_watchdog.scratch[0] == GUEST0 && znc_fake_watchdog.scratch[1] == GUEST1,
        "guest_words: the disarm puts the guest's words back");
    // Nested: the inner disarm keeps the record, the outer one restores.
    znc_arm(ZNC_CALLER_SOFT_RESET);
    znc_arm(ZNC_CALLER_VM_END);
    znc_step(ZNC_STEP_WIPE);
    znc_disarm();
    check(record_valid(ZNC_STEP_WIPE), "guest_words: the inner disarm keeps the record");
    znc_disarm();
    check(znc_fake_watchdog.scratch[0] == GUEST0 && znc_fake_watchdog.scratch[1] == GUEST1,
        "guest_words: the outer disarm puts them back");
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

// A covered shutdown hung at a step; the watchdog timer reset the chip
// through the PSM. chip_reset keeps the HAD_POR of the power-on.
static void hung(uint8_t caller, uint8_t step) {
    power_on();
    znc_fake_watchdog.scratch[4] = 0;
    znc_arm(caller);
    znc_step(step);
    znc_fake_chip_reset(ZNC_FAKE_TIMER);
}

static void boot_hang(void) {
    hung(ZNC_CALLER_SOFT_RESET, ZNC_STEP_LEAVE);
    // RESET pressed less than a second before would read as USB disk mode.
    znc_fake_powman.chip_reset |= POWMAN_CHIP_RESET_DOUBLE_TAP_BITS;
    znc_boot();
    uint8_t caller = 0, step = 0;
    bool earlier = true;
    check(znc_report(&caller, &step, &earlier), "boot_hang: the hang is reported with HAD_POR still set");
    check(caller == ZNC_CALLER_SOFT_RESET && step == ZNC_STEP_LEAVE && !earlier, "boot_hang: caller and step");
    check(strcmp(znc_caller_name(caller), "soft reset") == 0 && strcmp(znc_step_name(step), "leave") == 0,
        "boot_hang: names");
    check(znc_fake_watchdog.scratch[0] == 0 && znc_fake_watchdog.scratch[1] == 0, "boot_hang: record cleared");
    check(znc_fake_powman.chip_reset == POWMAN_CHIP_RESET_HAD_POR_BITS,
        "boot_hang: double-tap flag cleared, so the board boots ZenibaOS, not USB disk mode; HAD_POR left");
    // The record is gone; a second read in the same boot changes nothing.
    znc_fake_watchdog.scratch[0] = 0x5a3c0109u;
    znc_fake_watchdog.scratch[1] = ~0x5a3c0109u ^ 0x9e3779b9u;
    znc_boot();
    check(znc_report(&caller, &step, &earlier) && step == ZNC_STEP_LEAVE, "boot_hang: read once per boot");
    check(znc_fake_watchdog.scratch[0] == 0x5a3c0109u, "boot_hang: a second call touches nothing");
}

static void boot_hang_after_run_pin(void) {
    // The boot chain started with a RESET press; later a covered shutdown
    // hung and the watchdog reset the chip. chip_reset still shows the RUN
    // pin reset, and the hang is reported all the same.
    power_on();
    znc_fake_powman.chip_reset = POWMAN_CHIP_RESET_HAD_RUN_LOW_BITS;
    znc_fake_watchdog.scratch[4] = 0;
    znc_arm(ZNC_CALLER_SHUTDOWN);
    znc_step(ZNC_STEP_OBSERVE);
    znc_fake_chip_reset(ZNC_FAKE_TIMER);
    znc_boot();
    uint8_t caller = 0, step = 0;
    bool earlier = true;
    check(znc_report(&caller, &step, &earlier) && caller == ZNC_CALLER_SHUTDOWN && step == ZNC_STEP_OBSERVE &&
            !earlier,
        "boot_hang_after_run_pin: reported with HAD_RUN_LOW still set");
    check(znc_fake_watchdog.scratch[0] == 0 && znc_fake_watchdog.scratch[1] == 0,
        "boot_hang_after_run_pin: record cleared");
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
    znc_fake_chip_reset(ZNC_FAKE_TIMER);
    znc_boot();
    uint8_t caller, step;
    bool earlier = false;
    check(znc_report(&caller, &step, &earlier) && caller == ZNC_CALLER_SHUTDOWN && step == ZNC_STEP_WIPE && earlier,
        "boot_earlier: reported with the other watchdog's deadline");
}

// keep: scratch 0 and 1 hold no record of ours, and must stay as they are.
// Otherwise the record must be cleared.
static void expect_none_keep(const char *what, bool keep) {
    uint32_t w0 = znc_fake_watchdog.scratch[0], w1 = znc_fake_watchdog.scratch[1];
    znc_boot();
    uint8_t caller, step;
    bool earlier;
    char name[96];
    snprintf(name, sizeof name, "%s: not reported", what);
    check(!znc_report(&caller, &step, &earlier), name);
    if (keep) {
        snprintf(name, sizeof name, "%s: scratch 0 and 1 kept", what);
        check(znc_fake_watchdog.scratch[0] == w0 && znc_fake_watchdog.scratch[1] == w1, name);
    } else {
        snprintf(name, sizeof name, "%s: record cleared", what);
        check(znc_fake_watchdog.scratch[0] == 0 && znc_fake_watchdog.scratch[1] == 0, name);
    }
}

static void expect_none(const char *what) {
    expect_none_keep(what, false);
}

static void boot_power_on(void) {
    power_on();
    expect_none_keep("boot_power_on", true);
}

static void boot_power_on_with_record(void) {
    // A power-on or a debugger reset with an old record still there: every
    // hardware reset clears REASON.
    hung(ZNC_CALLER_SOFT_RESET, ZNC_STEP_LEAVE);
    znc_fake_watchdog.reason = 0;
    expect_none("boot_power_on_with_record");
}

static void boot_run_pin(void) {
    // RESET pressed twice while the shutdown hung, before the watchdog
    // fired: a hardware reset, so REASON reads 0.
    hung(ZNC_CALLER_SOFT_RESET, ZNC_STEP_LEAVE);
    znc_fake_chip_reset(ZNC_FAKE_RUN_PIN);
    znc_fake_powman.chip_reset |= POWMAN_CHIP_RESET_DOUBLE_TAP_BITS;
    expect_none("boot_run_pin");
    check((znc_fake_powman.chip_reset & POWMAN_CHIP_RESET_DOUBLE_TAP_BITS) != 0,
        "boot_run_pin: the double-tap flag is left to the board");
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
    // Words that are not a record of ours stay.
    hung(ZNC_CALLER_SHUTDOWN, ZNC_STEP_LEAVE);
    znc_fake_watchdog.scratch[1] ^= 1u;
    expect_none_keep("boot_bad_check", true);

    hung(ZNC_CALLER_SHUTDOWN, ZNC_STEP_LEAVE);
    znc_fake_watchdog.scratch[0] = 0x12345678u;
    znc_fake_watchdog.scratch[1] = ~0x12345678u ^ 0x9e3779b9u;
    expect_none_keep("boot_bad_magic", true);

    // A record of ours with a value no cover writes is cleared.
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
    expect_none_keep("boot_no_record", true);
}

static void boot_guest_words(void) {
    // An ordinary boot, and a guest's own watchdog timeout, with a guest's
    // words in scratch 0 and 1: nothing is reported and the words stay.
    power_on();
    znc_fake_watchdog.scratch[0] = GUEST0;
    znc_fake_watchdog.scratch[1] = GUEST1;
    expect_none_keep("boot_guest_words", true);
    guest_wdt(1000000u);
    znc_fake_chip_reset(ZNC_FAKE_TIMER);
    expect_none_keep("boot_guest_timeout", true);
    // A guest word with our magic but no matching check word stays too.
    znc_fake_reboot();
    znc_fake_watchdog.scratch[0] = 0x5a3c0209u;
    znc_fake_watchdog.scratch[1] = GUEST1;
    expect_none_keep("boot_guest_magic", true);
}

static void boot_clean_shutdown(void) {
    // A shutdown that finished, then an unrelated watchdog timeout (a guest's
    // machine.WDT ran out later).
    power_on();
    znc_arm(ZNC_CALLER_SHUTDOWN);
    znc_step(ZNC_STEP_WIPE);
    znc_disarm();
    guest_wdt(1000000u);
    znc_fake_chip_reset(ZNC_FAKE_TIMER);
    expect_none_keep("boot_clean_shutdown", true);
}

// ---- after a watchdog reset the watchdog is spent ---------------------------
//
// The boot kinds measured on the badge, and the cover's own reboot. After a
// timer reset CTRL keeps ENABLE with TIME 0. That watchdog does not run, so
// the cover must load its full time and leave the watchdog off after.

#define BOOT_MACHINE_RESET 0 // machine.reset(): a forced reset
#define BOOT_USB_EJECT 1     // zd_port_reboot(): watchdog_reboot(0, SRAM_END, delay)
#define BOOT_GUEST_WDT 2     // a guest's machine.WDT ran out
#define BOOT_COVER 3         // the cover's own reset after a hang

static void boot_from(int kind) {
    power_on();
    switch (kind) {
        case BOOT_MACHINE_RESET:
            znc_fake_watchdog.scratch[4] = 0;
            znc_fake_chip_reset(ZNC_FAKE_FORCE);
            break;
        case BOOT_USB_EJECT:
            znc_fake_watchdog.scratch[4] = 0;
            znc_fake_watchdog.ctrl = WATCHDOG_CTRL_ENABLE_BITS | 10000u;
            znc_fake_watchdog.load = 10000u;
            znc_fake_chip_reset(ZNC_FAKE_TIMER);
            break;
        case BOOT_GUEST_WDT:
            guest_wdt(2000000u);
            znc_fake_chip_reset(ZNC_FAKE_TIMER);
            break;
        default:
            znc_arm(ZNC_CALLER_SHUTDOWN);
            znc_step(ZNC_STEP_LEAVE);
            znc_fake_chip_reset(ZNC_FAKE_TIMER);
            break;
    }
    znc_boot();
}

static void boot_state(const char *what, int kind) {
    static const uint32_t ctrl[] = {0, WATCHDOG_CTRL_ENABLE_BITS, WATCHDOG_CTRL_ENABLE_BITS, WATCHDOG_CTRL_ENABLE_BITS};
    static const uint32_t reason[] = {WATCHDOG_REASON_FORCE_BITS, WATCHDOG_REASON_TIMER_BITS,
        WATCHDOG_REASON_TIMER_BITS, WATCHDOG_REASON_TIMER_BITS};
    static const uint32_t scratch4[] = {0, 0, NON_REBOOT_MAGIC, NON_REBOOT_MAGIC};
    char name[96];
    snprintf(name, sizeof name, "%s: CTRL, REASON and scratch 4 as measured", what);
    check(znc_fake_watchdog.ctrl == ctrl[kind] && znc_fake_watchdog.reason == reason[kind] &&
            znc_fake_watchdog.scratch[4] == scratch4[kind],
        name);
    snprintf(name, sizeof name, "%s: a spent watchdog does not fire", what);
    check(!znc_fake_fires_within(0xffffffu), name);
}

// One covered stretch: the full cover while armed, nothing after.
static void covered(const char *what, uint8_t outer, uint8_t inner) {
    char name[128];
    znc_arm(outer);
    if (inner != 0) {
        znc_arm(inner);
    }
    znc_step(ZNC_STEP_LEAVE);
    snprintf(name, sizeof name, "%s: the cover loads its full time", what);
    check(enabled() && znc_fake_watchdog.load == COVER_US, name);
    snprintf(name, sizeof name, "%s: it would reset at 12 s and not before", what);
    check(znc_fake_fires_within(COVER_US) && !znc_fake_fires_within(COVER_US - 1u), name);
    snprintf(name, sizeof name, "%s: no earlier deadline is recorded", what);
    check(record_valid(ZNC_STEP_LEAVE) && (znc_fake_watchdog.scratch[0] & 0x1000u) == 0, name);
    znc_fake_now_us += 150000u;
    if (inner != 0) {
        znc_disarm();
    }
    znc_disarm();
    snprintf(name, sizeof name, "%s: the watchdog is left disabled", what);
    check(!enabled() && !znc_fake_fires_within(0xffffffu), name);
}

static void after_boot(const char *what, int kind) {
    char name[128];
    boot_from(kind);
    uint8_t caller, step;
    bool earlier = true;
    snprintf(name, sizeof name, "%s: a hang is reported only after the cover's own reset", what);
    check(znc_report(&caller, &step, &earlier) == (kind == BOOT_COVER), name);
    if (kind == BOOT_COVER) {
        snprintf(name, sizeof name, "%s: the hang names the shutdown, not an earlier deadline", what);
        check(caller == ZNC_CALLER_SHUTDOWN && step == ZNC_STEP_LEAVE && !earlier, name);
    }
    boot_state(what, kind);
    snprintf(name, sizeof name, "%s, first soft reset", what);
    covered(name, ZNC_CALLER_SOFT_RESET, ZNC_CALLER_VM_END);
    snprintf(name, sizeof name, "%s, shutdown", what);
    covered(name, ZNC_CALLER_SHUTDOWN, 0);
    snprintf(name, sizeof name, "%s, second shutdown", what);
    covered(name, ZNC_CALLER_SHUTDOWN, 0);
    snprintf(name, sizeof name, "%s, VM end", what);
    covered(name, ZNC_CALLER_VM_END, 0);
}

static void stall_after(const char *what, int kind) {
    // The first stop after such a boot hangs: the full cover resets the chip,
    // and the next boot reports it once, without an earlier deadline.
    char name[128];
    boot_from(kind);
    znc_arm(ZNC_CALLER_SHUTDOWN);
    znc_step(ZNC_STEP_TEST_STALL);
    snprintf(name, sizeof name, "%s, stall: the full cover is loaded", what);
    check(znc_fake_fires_within(COVER_US) && !znc_fake_fires_within(COVER_US - 1u), name);
    znc_fake_chip_reset(ZNC_FAKE_TIMER);
    znc_boot();
    uint8_t caller = 0, step = 0;
    bool earlier = true;
    snprintf(name, sizeof name, "%s, stall: reported with earlier False", what);
    check(znc_report(&caller, &step, &earlier) && caller == ZNC_CALLER_SHUTDOWN && step == ZNC_STEP_TEST_STALL &&
            !earlier,
        name);
    znc_fake_chip_reset(ZNC_FAKE_FORCE);
    znc_boot();
    snprintf(name, sizeof name, "%s, stall: reported once", what);
    check(!znc_report(&caller, &step, &earlier), name);
}

static void guest_after(const char *what, int kind) {
    // A guest arms machine.WDT after such a boot: its running watchdog keeps
    // today's rules.
    char name[128];
    boot_from(kind);
    guest_wdt(1000000u);
    znc_arm(ZNC_CALLER_SHUTDOWN);
    snprintf(name, sizeof name, "%s, guest WDT: its earlier deadline is kept", what);
    check(znc_fake_watchdog.load == 1000000u && (znc_fake_watchdog.scratch[0] & 0x1000u) != 0, name);
    znc_fake_now_us += 300000u;
    znc_disarm();
    snprintf(name, sizeof name, "%s, guest WDT: enabled again with the rest of its time", what);
    check(enabled() && znc_fake_watchdog.load == 700000u, name);
}

static void spent(int kind) {
    static const char *const names[] = {"machine.reset()", "USB disk eject", "guest WDT expiry", "cover reboot"};
    after_boot(names[kind], kind);
    stall_after(names[kind], kind);
    guest_after(names[kind], kind);
}

static void boot_spent_machine_reset(void) {
    spent(BOOT_MACHINE_RESET);
}

static void boot_spent_usb_eject(void) {
    spent(BOOT_USB_EJECT);
}

static void boot_spent_guest_wdt(void) {
    spent(BOOT_GUEST_WDT);
}

static void boot_spent_cover(void) {
    spent(BOOT_COVER);
}

int main(void) {
    case_arm_disarm();
    case_nesting();
    case_guest_words();
    case_restore_longer();
    case_restore_shorter();
    case_restore_reboot();
    struct {
        const char *name;
        boot_case_t f;
    } boots[] = {
        {"boot_hang", boot_hang},
        {"boot_hang_after_run_pin", boot_hang_after_run_pin},
        {"boot_next", boot_next},
        {"boot_earlier", boot_earlier},
        {"boot_power_on", boot_power_on},
        {"boot_power_on_with_record", boot_power_on_with_record},
        {"boot_run_pin", boot_run_pin},
        {"boot_intentional", boot_intentional},
        {"boot_damaged", boot_damaged},
        {"boot_guest_words", boot_guest_words},
        {"boot_clean_shutdown", boot_clean_shutdown},
        {"boot_spent_machine_reset", boot_spent_machine_reset},
        {"boot_spent_usb_eject", boot_spent_usb_eject},
        {"boot_spent_guest_wdt", boot_spent_guest_wdt},
        {"boot_spent_cover", boot_spent_cover},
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
