# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U04: screen off and software sleep, a shell extension frozen
# into the U04 image (docs/reference-apps.md).
#
#   300 "Screen off"  resume() a foreground held by Home, open the "blank"
#                     screen, backlight 0. The apps keep running and their
#                     transfers complete. The blank screen receives every
#                     press, HOME included; the first one turns the
#                     backlight on and gives the display back (resume(), or
#                     the launcher). That press is not delivered to the app.
#   310 "Sleep"       quiesce(): both slots stopped and verified empty,
#                     every transfer ended, the link left. Only then the
#                     "sleep" screen and backlight 0, and each loop pass
#                     waits SLEEP_POLL_MS longer, so input is polled
#                     slower. Any press wakes: backlight on, then
#                     start_defaults() starts the saved worker and
#                     foreground with higher generations and joins the
#                     network again. If quiesce() fails nothing sleeps.
#
# Backlight (HF10, option 1): attach() makes BACKLIGHT_ON, 128 of 255, the
# shell's level with set_level(); every place that lights the panel again
# restores it. The board boots at 230 (BACKLIGHT_DEFAULT in board-services
# display.c, kept for the board test and P08); 128 draws about 51 mA less.
# Recovery and disk mode run at 230 (SET00); the shell then restores 128.
#
# Software sleep only: the MCU's dormant modes are not used in V1.
import time

ROW_BLANK = 300
ROW_SLEEP = 310
MODE_BLANK = "blank"
MODE_SLEEP = "sleep"
BACKLIGHT_ON = 128  # the shell's level (HF10); the board boots at 230
SLEEP_POLL_MS = 15  # under the shell's 20 ms slow-hook warning

_sleep = time.sleep_ms  # fixtures replace this
STATE = {"asleep": False, "wakes": 0, "dark": False}


def _light(sh, level):
    try:
        sh.board.backlight(level)
    except Exception as e:  # noqa: BLE001 - a dark panel is not worth a crash
        sh.log("backlight(%d) raised %r" % (level, e))


class Blank:
    def draw(self, sh):
        sh.clear()
        sh.present()

    def key(self, sh, keys):
        # The wake press: consumed here, never posted to the app.
        _light(sh, BACKLIGHT_ON)
        STATE["dark"] = False
        sh.log("screen on")
        if not sh.resume():
            sh.open_launcher("")


class Sleep:
    def draw(self, sh):
        sh.clear()
        sh.present()

    def key(self, sh, keys):
        wake(sh)


def blank(sh, keys):
    """Row 300."""
    sh.resume()
    sh.open_screen(MODE_BLANK)
    _light(sh, 0)
    STATE["dark"] = True
    sh.log("screen off")
    return True


def sleep(sh, keys):
    """Row 310."""
    if not sh.quiesce():
        sh.say("An app did not stop")
        sh.dirty = True
        sh.log("sleep refused: quiesce() failed")
        return False
    STATE["asleep"] = True
    sh.open_screen(MODE_SLEEP)
    _light(sh, 0)
    STATE["dark"] = True
    sh.log("sleep: apps stopped, network off")
    return True


def wake(sh):
    if not STATE["asleep"]:
        return
    STATE["asleep"] = False
    STATE["wakes"] += 1
    _light(sh, BACKLIGHT_ON)
    STATE["dark"] = False
    sh.log("wake: starting the saved apps")
    sh.open_launcher("")
    sh.start_defaults()


def slow_poll(sh):
    """The step hook: while asleep each loop pass waits SLEEP_POLL_MS."""
    # A dark panel must never outlive the screen that made it dark: if the
    # blank or sleep mode is left without a key (a crash, a stop), light up.
    if STATE["dark"] and sh.mode != MODE_BLANK and sh.mode != MODE_SLEEP:
        _light(sh, BACKLIGHT_ON)
        STATE["dark"] = False
    if STATE["asleep"] and sh.mode == MODE_SLEEP:
        _sleep(SLEEP_POLL_MS)


def attach(sh):
    STATE["asleep"] = False
    sh.add_screen(MODE_BLANK, Blank())
    sh.add_screen(MODE_SLEEP, Sleep())
    sh.add_row(ROW_BLANK, "Screen off", blank, "Panel off; apps keep running. Any button wakes.")
    sh.add_row(ROW_SLEEP, "Sleep", sleep, "Stop apps and Wi-Fi. Any button restarts the saved apps.")
    sh.on("step", lambda: slow_poll(sh))
    # Last, so a failed attach leaves the board's level. set_level() makes
    # 128 the shell's wearer level (SET00): it lights the panel now, only a
    # display that started, and the shell restores it after recovery, USB
    # disk mode and an auto-blank wake.
    sh.set_level(BACKLIGHT_ON)
