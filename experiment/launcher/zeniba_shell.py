# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U01: the firmware shell. Frozen into the U01 image and run by its
# main.py on core 0, so it works whatever the public volume holds: missing,
# corrupt or full of broken apps.
#
# Boot, in this order (docs/launcher.md):
#
#   1. Disk-mode boot (S05: double-tap RESET or a request from the launcher
#      or recovery): draw the USB disk screen and run zeniba_disk.run().
#      Nothing else starts: no runtime, no guest, no radio.
#   2. Recovery gesture: C held while the badge starts opens recovery and
#      starts nothing saved. Read from the pins before the input service
#      claims them.
#   3. Unusable public volume (S03): on-screen recovery, no app.
#   4. Ordinary boot: the S03 selection and the S06 boot reader. The saved
#      worker and foreground are resolved with zeniba_packages.find() and
#      registered before the first run(). The worker is spawned first, as
#      an independent instance, and given WORKER_START_MS to start or fail.
#      Then the foreground launches. Only after it is running, or has
#      failed into the launcher, does the network service start and the
#      Wi-Fi join begin (S06 attach/start), so association never delays the
#      first frame.
#
# The system loop then polls the buttons, the network service and the
# runtime. A foreground that is missing, fails to start, raises or exits
# returns the display to the built-in launcher with the reason; an
# independent worker keeps running. Home holds the foreground (P08 latch)
# and opens the launcher; launching another app replaces it, while A on the
# held app's own launcher row resumes that held instance instead.
#
# The launcher lists zeniba_packages.scan() as pages of 3 x 2 icons, with the
# selected entry's name and role below; Home on the grid opens and closes a
# status and details panel. It shows each package's role and
# display compatibility. A launch re-resolves the package with find() and
# registers it under FG_REF or WORKER_REF just before the supervisor launch.
# Registration after run() needs the U01 runtime rule: system code between
# run() calls, no launch pending (OSError(EBUSY) otherwise). So any number
# of listed packages can be launched, not just eight registered at boot.
#
# Extensions (U02-U04) are frozen modules named in EXTENSIONS. Each one
# that imports gets attach(shell) on an ordinary boot only, once the
# disk-mode, gesture and volume checks have chosen it, so recovery never
# depends on extension code; it adds launcher rows (add_row), screens
# (add_screen) and hooks (on). A module that is absent is skipped; one that
# fails to import or whose attach() raises is logged and everything it
# registered is dropped, so the boot continues without it. Every
# hook, row action and screen call runs on this loop between run() calls,
# never inside a guest callback, and an exception from one is logged and
# contained. docs/launcher.md, "For later tasks", is the contract.
#
# Settings shell contract (SET00, docs/launcher.md, "Input, idle and the
# backlight"). Nothing in it acts until an extension opts in.
#   * Navigation repeat: an extension screen with a `repeat` mask (A, C, UP,
#     DOWN only) gets key() again while one of those is held, after
#     REPEAT_DELAY_MS and then every REPEAT_MS, with Shell.repeating set.
#     Only a press made on that screen repeats: a hold carried over from
#     the screen before, or from a wake press, never does. Core screens and
#     apps get no repeat.
#   * Idle: every button edge, repeat and touch() is activity; idle_ms() is
#     the time since the last.
#   * Auto blank: with auto_blank_ms > 0, the backlight goes off after that
#     much idle time, without changing the mode or drawing: the screen,
#     its pending state, a held or running foreground, the worker and the
#     network are left alone. The first press afterwards only lights the
#     panel again and is consumed, HOME included. Recovery, the erase
#     confirmation, disk mode, U04's manual blank and sleep, a screen whose
#     `awake` is true and any keep_awake() owner never blank.
#   * Backlight: recovery, its confirmation and USB disk mode always run
#     at BACKLIGHT_BOOT (230). Leaving them, and every wake, restores the
#     wearer's level: set_level(), or 230 until something sets one.
import sys
import time

import zeniba_ui as ui
import zeniba_volumes as zv
from zeniba_ui import printable, wrap

FG = 0
WORKER = 1
# App references the shell uses. The boot registers both before the first
# run(); the launcher re-registers them before each launch. Once the launch
# has been acknowledged (its started or failed notice taken), the shell
# registers the reference again with an empty entry, which the loader
# refuses: a guest that spawns 1 or 2 gets a worker that runs no code.
FG_REF = 1
WORKER_REF = 2
# The reference a foreground passes to _zeniba.spawn_worker() for a worker it
# owns. Before each foreground launch the shell points it at that package's
# own worker entry, or, if it has none and the reference names another
# package's worker, at an entry the loader refuses. While another foreground
# is live (start_defaults()), only after the worker spawn.
OWNED_REF = 3

# Frozen shell extensions, attached in this order if present.
EXTENSIONS = ("zeniba_procman", "zeniba_prefs", "zeniba_files", "zeniba_netapi", "zeniba_power")
# Shell.on() events: "notice"(n), "started"(slot, gen, proc), "home"(gen)
# returning True when handled, "before_launch"(role, pkg), "step"().
# "blank"() and "wake"(why) report the SET00 auto blank.
EVENTS = ("notice", "started", "home", "before_launch", "step", "blank", "wake")
# Modes the shell draws itself; add_screen() takes any other name.
CORE_MODES = ("app", "launcher", "recovery", "confirm", "disk")
# Launcher rows after the packages, by order. Reserved: U02 100-199,
# U03 200-299, U04 300-399.
ROW_DISK = 900
ROW_RECOVERY = 910
# A hook that takes longer is logged.
HOOK_SLOW_MS = 20
# Stops the shell asked for and has not yet seen end.
EXPECT_MAX = 8

TICK_MS = 5
WORKER_START_MS = 1000
FG_START_MS = 3000
SETTLE_MS = 3000
STOP_MS = 3000
WORKER_STACK = 16 * 1024
# The shell keeps the most recent notices and events only, so a long
# session does not grow the heap.
NOTICES_MAX = 32
EVENTS_MAX = 128

# The event kind a foreground receives for button presses; the argument is
# the mask of buttons pressed since the last event (A 0x10, B 0x08,
# C 0x04, UP 0x02, DOWN 0x01). HOME is the shell's and never delivered.
EV_BUTTONS = 0x4201
# The event kind a foreground receives, argument 0, when resume() ends a
# Home hold: after the events queued while it was held, so it can redraw.
EV_RESUMED = 0x4202

# Supervisor notice kinds and stop reasons (zeniba_supervisor.h).
STARTED = 1
STOPPED = 2
REQUESTED = 1
STOPPED_BY_OWNER = 2
OWNER_STOPPED = 3
REPLACED = 4
EXITED = 5
START_FAILED = 6
RAISED = 7
REASON_TEXT = {REQUESTED: "stopped", STOPPED_BY_OWNER: "stopped by its owner", OWNER_STOPPED: "its owner stopped",
               REPLACED: "replaced", EXITED: "exited", START_FAILED: "failed to start", RAISED: "raised"}
PHASE_STARTING = 1
PHASE_RUNNING = 2
PHASE_HELD = 3
PHASE_STOPPING = 4
STALE = -3
# Exception classes of the bounded error detail (zeniba_supervisor.h).
EXC_NAMES = {1: "an exception", 2: "MemoryError", 3: "KeyboardInterrupt", 4: "RuntimeError", 5: "TypeError",
             6: "ValueError", 7: "AttributeError", 8: "NameError", 9: "ImportError", 10: "OSError",
             11: "LookupError", 12: "ArithmeticError", 13: "AssertionError", 0xF0: "no registered app",
             0xF1: "no context", 0xF2: "a native lock held", 0xF3: "the wrong core"}

# Recovery gesture: C (GPIO 10, active low) held while the badge starts.
GESTURE_PIN = 10
GESTURE_MASK = 0x04
# Trust anchor for the network service: DER, on the public volume.
TRUST_FILE = zv.PUBLIC_ROOT + "/ca.der"
TRUST_MAX = 4096

EBUSY = 16

# The launcher grid: GRID_COLS x GRID_ROWS cells a page, in reading order.
GRID_COLS = 3
GRID_ROWS = 2
PAGE = GRID_COLS * GRID_ROWS
CELL_W = 53
CELL_H = 29
GRID_Y = 15
NAME_Y = 74
NOTE_Y = 83
# The selected icon hops after Up or Down: its offset from each time on, ms.
BOUNCE = ((0, 0), (40, -2), (80, -1))
BOUNCE_MS = 120

# Screen: 160 x 120, 5 x 7 glyphs at 6 px per character. LINE is the pitch of
# Shell.lines(). The look of the firmware's own screens is zeniba_ui's;
# clear() without a colour stays black, which Screen off and Sleep rely on.
W = 160
H = 120
COLS = 26
LINE = 9
BLACK = 0
WHITE = 0xFFFF
HOME_REASON = "Home"  # why the launcher opened after a Home press

A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01
HOME = 0x20

# SET00. Buttons a screen may opt into repeating, and the timing.
REPEAT_KEYS = A | C | UP | DOWN
REPEAT_DELAY_MS = 400
REPEAT_MS = 120
# The level the board lights the panel at (BACKLIGHT_DEFAULT in
# experiment/board-services/src/display.c) and the screens that always use
# it, whatever the wearer chose, so recovery and disk mode stay readable.
BACKLIGHT_BOOT = 230
BRIGHT_MODES = ("recovery", "confirm", "disk")
# Modes the auto blank never darkens. "blank" and "sleep" are U04's: they
# own the backlight themselves and take the first press.
AWAKE_MODES = BRIGHT_MODES + ("blank", "sleep")

_ticks = time.ticks_ms
_diff = time.ticks_diff


def _deadline(ms):
    return time.ticks_add(_ticks(), ms)


def _log(text):
    print("ZenibaOS: " + text)


def _boot_buttons():
    """The buttons held now, from the pins, before the input service
    claims them. Only the recovery gesture is read."""
    try:
        import machine

        pin = machine.Pin(GESTURE_PIN, machine.Pin.IN, machine.Pin.PULL_UP)
        time.sleep_us(100)
        return GESTURE_MASK if pin.value() == 0 else 0
    except Exception:  # noqa: BLE001 - no gesture is the safe answer
        return 0


def _start_core1(z):
    """Starts the P04 worker dispatcher on core 1 once per boot."""
    import _thread

    _thread.stack_size(WORKER_STACK)
    _thread.start_new_thread(z.worker_loop, ())
    end = _deadline(1000)
    while not z.worker_ready() and _diff(end, _ticks()) > 0:
        time.sleep_ms(1)
    return z.worker_ready()


def error_text(detail):
    cls = detail >> 24
    line = detail & 0xFFFFFF
    name = EXC_NAMES.get(cls, "error %d" % cls)
    return name + (" at line %d" % line if line and cls < 0xF0 else "")


def stop_text(reason, detail):
    text = REASON_TEXT.get(reason, "stopped")
    if reason in (START_FAILED, RAISED):
        text += ": " + error_text(detail)
    return text


class Item:
    """One launcher row: a package, or a row from add_row() whose action is
    called as action(shell, keys)."""

    def __init__(self, label, pkg=None, action=None, detail="", order=0, key=None):
        self.label = label
        self.pkg = pkg
        self.action = action
        self.detail = detail
        self.order = order
        # What scan() finds the row by again: the package folder name, or
        # the add_row() registration number. Labels need not be unique.
        self.key = key


class Proc:
    """What the shell knows about one slot's occupant (Shell.procs). gen is
    the supervisor generation; owner_gen the owning foreground's, or 0 for
    an independent worker; held is True while Home holds the foreground."""

    def __init__(self, gen, pkg_id, label, role, owner_gen=0):
        self.gen = gen
        self.pkg_id = pkg_id
        self.label = label
        self.role = role
        self.owner_gen = owner_gen
        self.held = False

    def __repr__(self):
        return "<Proc %s %d %r%s%s>" % (self.role, self.gen, self.pkg_id,
                                        " owner %d" % self.owner_gen if self.owner_gen else "",
                                        " held" if self.held else "")


def owned_entry(p):
    """(root, entry) for OWNED_REF before p's foreground launches: its own
    worker, or (root, "") when it has none, which the loader refuses."""
    try:
        return p.launch("worker")
    except ValueError:
        return (p.root, "")


def _home_motion():
    """The Display page's Home motion setting. On in an image without that
    page, and while it is not loaded."""
    page = sys.modules.get("zeniba_display")
    try:
        return page is None or page.home_motion()
    except Exception:  # noqa: BLE001 - a preference never stops the launcher
        return True


def _row_disk(sh, keys):
    return sh.disk_request()


def _row_recovery(sh, keys):
    return sh.open_recovery("")


class Shell:
    def __init__(self, log=_log, console=print):
        import _zeniba
        import _zeniba_board

        self.z = _zeniba
        self.board = _zeniba_board
        self.log = log
        self.console = console
        self.display_ok = False
        self.board_ok = False
        self.presses = 0
        self.zn = None
        self.runtime = False
        self.mode = None
        self.reason = ""
        self.message = ""
        self.good = False  # message reports a success; say() sets both
        self.moved = False  # the selection moved since say(): the grid drops it
        self.reason_good = False  # the same for reason, on the launcher
        self.items = []
        self.page_icons = [None] * PAGE
        self.sel = 0
        # The launcher's own row: sel while the launcher shows, kept while
        # recovery borrows sel for its menu.
        self.lsel = 0
        self.top = 0
        self.panel = False  # the launcher's status and details panel
        self.bounce = None  # when the selected icon began to hop, or None
        self.bounce_dy = 0
        self.catalog = None
        self.fg_gen = 0
        self.fg_label = None
        self.wk_gen = 0
        self.wk_label = None
        self.worker_note = ""
        self.notices = []
        self.svc = None
        self.wifi = None
        self.net_note = "off"
        self.recovery_items = []
        self.confirm = None
        self.dirty = True
        self.safe = False
        self.selection = None
        self.events = []  # (what, ms, fields), the last EVENTS_MAX
        # The extension seams (docs/launcher.md, "For later tasks").
        self.procs = {FG: None, WORKER: None}
        self.rows = []  # (order, seq, label, action, detail, owner)
        self.screens = {}  # mode: (screen, owner)
        self.hooks = dict((e, []) for e in EVENTS)  # event: [(fn, owner)]
        self.extensions = []
        self.expected = []  # (slot, gen) of stops the shell requested
        self.ops = 0  # launches, stops and deletions in progress (busy())
        self.owned_ref = None  # what OWNED_REF names: (root, entry) or None
        self.ref_roots = {}  # FG_REF/WORKER_REF: the root last registered
        self.to_clear = []  # of those, the refs to register empty again
        self.deleting = 0  # open busy_begin() sections
        self.next_fg = (None, None)  # (label, pkg_id) of a queued launch
        self._seq = 0
        self._owner = None
        self._depth = 0
        # SET00: input, idle and the backlight (docs/launcher.md).
        self.held = 0  # buttons the input service reports held
        self.last_input = _ticks()  # last button edge, repeat or touch()
        self.repeating = False  # True during a repeated screen.key()
        self.rep_key = 0  # the one button repeating, or 0
        self.rep_mode = None
        self.rep_seq = 0
        self.rep_at = 0
        self.screen_seq = 0  # counts open_screen() calls
        self.auto_blank_ms = 0  # 0: never
        self.blanked = False
        self.level = None  # the wearer's backlight level; None: BACKLIGHT_BOOT
        self.bright = False  # the shell lit a BRIGHT_MODES screen at 230
        self.awake = []  # keep_awake() owners
        self.add_row(ROW_DISK, "USB disk mode", _row_disk, "Restart as a USB drive to copy apps. Eject to restart.")
        self.add_row(ROW_RECOVERY, "Storage and recovery", _row_recovery, "Volume state, retry, format.")

    # ---- small helpers ----

    def note(self, what, **fields):
        self.events.append((what, _ticks(), fields))
        if len(self.events) > EVENTS_MAX:
            self.events.pop(0)

    def ensure_runtime(self):
        if self.runtime:
            return True
        self.z.init()
        ok = _start_core1(self.z)
        self.runtime = True
        if not ok:
            self.log("worker dispatcher did not start; workers cannot run")
        return ok

    def pump(self, ms, until=None):
        self.ensure_runtime()
        end = _deadline(ms)
        while True:
            self._tick()
            if until is not None and until():
                return True
            if _diff(end, _ticks()) <= 0:
                return until is not None and until()

    def collect(self):
        """Takes the supervisor's notices and applies them."""
        if not self.runtime:
            return
        for n in self.z.notices():
            kind, slot, gen, reason, detail = n
            self.notices.append(n)
            if len(self.notices) > NOTICES_MAX:
                self.notices.pop(0)
            if kind == STARTED:
                self.emit("started", slot, gen, self.started(slot, gen))
            elif kind == STOPPED:
                self.ended(slot, gen, reason, detail)
            self.emit("notice", n)
        if self.to_clear:
            self.clear_refs()

    def used(self, ref):
        """A launch from ref is being made, or was given up: once nothing is
        pending, clear_refs() registers ref with an empty entry."""
        if ref in self.ref_roots and ref not in self.to_clear:
            self.to_clear.append(ref)

    def clear_refs(self):
        """Registers each used FG_REF/WORKER_REF as (root, ""), which the
        loader refuses, so a guest's spawn_worker(1) or (2) runs no code.
        Registration is refused while any launch is pending, so this cannot
        overtake the launch that used the reference; it is tried again after
        the next notices."""
        for ref in list(self.to_clear):
            try:
                self.z.register_package(ref, self.ref_roots[ref], "")
            except OSError as e:
                if e.args[0] == EBUSY:
                    return
                self.log("cannot clear app reference %d: %r" % (ref, e))
            self.to_clear.remove(ref)

    def ended(self, slot, gen, reason, detail):
        """Applies one STOPPED notice."""
        if self.svc is not None:
            try:
                self.svc.instance_stopped(slot, gen)
            except Exception:  # noqa: BLE001
                pass
        p = self.procs[slot]
        if p is not None and p.gen == gen:
            self.procs[slot] = None
        expected = (slot, gen) in self.expected
        if expected:
            self.expected.remove((slot, gen))
        if slot == FG and gen == self.fg_gen:
            self.fg_gen = 0
            if expected:
                # stop_slot(), stop_package() or quiesce(): no error.
                self.log("foreground %s stopped by the shell" % self.fg_label)
                self.note("fg_stopped", reason=reason, detail=detail, expected=True)
                if self.mode == "app":
                    self.open_launcher("")
            elif reason != REPLACED:
                why = "%s %s" % (self.fg_label, stop_text(reason, detail))
                self.log("foreground " + why)
                self.note("fg_stopped", reason=reason, detail=detail)
                self.open_launcher(why)
        elif slot == WORKER and gen == self.wk_gen:
            self.wk_gen = 0
            self.worker_note = "%s %s" % (self.wk_label, stop_text(reason, detail))
            self.log("worker " + self.worker_note)
            self.note("wk_stopped", reason=reason, detail=detail)
            self.dirty = True

    def started(self, slot, gen):
        """The Proc for a STARTED notice. A worker the shell did not spawn is
        one a foreground spawned through OWNED_REF: it gets the owner's
        package and label."""
        p = self.procs[slot]
        if p is not None and p.gen == gen:
            return p
        if slot == FG:
            label, pkg_id = self.next_fg
            p = Proc(gen, pkg_id, label, "foreground")
        else:
            owner = self.z.owner(WORKER)
            fg = self.procs[FG]
            if owner and fg is not None and fg.gen == owner:
                p = Proc(gen, fg.pkg_id, fg.label, "worker", owner)
            else:
                p = Proc(gen, None, "worker %d" % gen, "worker", owner)
            self.wk_gen = gen
            self.wk_label = p.label
            self.worker_note = "%s running" % p.label
            self.log("worker %s started as instance %d, owned by %d" % (p.label, gen, owner))
            self.note("wk_owned", gen=gen, owner=owner)
            self.dirty = True
        self.procs[slot] = p
        return p

    def expect(self, slot, gen):
        """Marks a stop the shell requests, so its notice opens no error."""
        if (slot, gen) not in self.expected:
            self.expected.append((slot, gen))
            if len(self.expected) > EXPECT_MAX:
                self.expected.pop(0)

    def stopped(self, slot, gen):
        for n in self.notices:
            if n[0] == STOPPED and n[1] == slot and n[2] == gen:
                return n
        return None

    def register(self, ref, root, entry):
        """Registers a package, waiting out a pending launch. Returns None
        or the reason it could not be registered."""
        end = _deadline(SETTLE_MS)
        while True:
            try:
                self.z.register_package(ref, root, entry)
                if ref in (FG_REF, WORKER_REF):
                    self.ref_roots[ref] = root
                    if ref in self.to_clear:
                        self.to_clear.remove(ref)
                return None
            except OSError as e:
                if e.args[0] != EBUSY:
                    return "cannot register: %r" % (e,)
            if _diff(end, _ticks()) <= 0:
                return "another program is still starting; try again"
            self._tick()

    # ---- display ----

    def fill(self, x, y, w, h, color):
        if self.display_ok:
            self.board.fill(x, y, w, h, color)

    def clear(self, color=BLACK):
        self.fill(0, 0, W, H, color)

    def text(self, x, y, s, color=WHITE, scale=1):
        if self.display_ok:
            self.board.text(x, y, printable(s), scale, color)

    def present(self):
        if not self.display_ok:
            return
        end = _deadline(200)
        while self.board.present() != 0 and _diff(end, _ticks()) > 0:
            self.board.ready()

    def lines(self, y, text, color=WHITE, rows=99):
        for s in wrap(text)[:rows]:
            self.text(2, y, s, color)
            y += LINE
        return y

    # ---- boot ----

    def boot(self):
        held = _boot_buttons()
        try:
            import zeniba_disk as zd
        except ImportError:
            zd = None
        if zd is not None and zd.disk_boot():
            return self.disk_boot(zd)
        self.init_board()
        if held & GESTURE_MASK:
            self.safe = True
            self.log("recovery gesture (C held): saved apps not started")
            self.note("gesture")
            return self.open_recovery("C was held at start: saved apps were not started.")
        if zv.needs_recovery():
            self.log("public volume unusable: %s %s" % zv.public_state())
            return self.open_recovery("The app volume cannot be used.")
        # An ordinary boot: only now does extension code run.
        self.attach_extensions()
        if not zv.layout_ok():
            for issue in zv.report()["public_issues"]:
                self.log("public volume layout: " + issue)
        import zeniba_settings

        sel = zeniba_settings.load()
        self.selection = sel
        self.log("boot selection foreground=%r worker=%r (%s%s)" % (
            sel["foreground"], sel["worker"], sel["source"], ", " + sel["reason"] if sel["reason"] else ""))
        try:
            import zeniba_wifi

            self.wifi = zeniba_wifi
            zeniba_wifi.boot_read(self.console)
        except ImportError:
            self.wifi = None
        self.start_saved(sel["worker"], sel["foreground"])
        self.start_network()

    def init_board(self):
        try:
            st_rtc, st_display = self.board.init()
        except Exception as e:  # noqa: BLE001 - recovery still runs on the console
            self.log("board services failed: %r" % (e,))
            return
        self.board_ok = True
        self.log("clock %s" % self.board.clock_sync())
        self.display_ok = st_display == 0
        if not self.display_ok:
            self.log("display init status %d; console only" % st_display)

    def disk_boot(self, zd):
        self.init_board()
        self.mode = "disk"
        self.draw_disk("The computer owns the app drive. Copy files, then eject it to restart.")

        def log(s):
            print(s)
            if "ejected" in s:
                self.draw_disk("Drive ejected; restarting.")

        if not zd.run(log):
            self.open_recovery("USB disk mode was refused. Press RESET to restart normally.")
            return False
        return True

    def draw_disk(self, msg):
        self.bright_screen()
        ui.screen(self, "USB DISK MODE", rail=ui.KEY)
        # A floppy disk: shell, shutter with its slot, label.
        self.fill(64, 20, 32, 30, ui.FOCUS)
        self.fill(94, 20, 2, 2, ui.CANVAS)
        self.fill(71, 20, 18, 10, ui.INK)
        self.fill(82, 22, 4, 6, ui.FOCUS)
        self.fill(68, 35, 24, 15, ui.TEXT)
        self.fill(71, 39, 18, 1, ui.RULE)
        self.fill(71, 43, 12, 1, ui.RULE)
        ui.paragraph(self, 56, msg, ui.TEXT, 4, 9)
        ui.keys(self, (("HOME+RESET", "FIRMWARE"),), 97)
        ui.keys(self, (("RESET", "RESTART"),))
        self.present()

    def resolve(self, name, role):
        """(root, entry, label, package) for a saved name, or (None, reason,
        label, package)."""
        import zeniba_packages as zp

        p = zp.find(name)
        label = p.label if p.label else name
        try:
            root, entry = p.launch(role)
        except ValueError as e:
            st = p.status()
            return None, "%s %r %s: %s" % (role, name, "is missing" if st == zp.MISSING else "cannot start",
                                            e.args[0] if e.args else st), label, p
        return root, entry, label, p

    def start_saved(self, worker, foreground):
        """The boot launch order: worker, then foreground."""
        wk = fg = None
        why = ""
        if worker is not None:
            wk = self.resolve(worker, "worker")
            if wk[0] is None:
                self.worker_note = wk[1]
                self.log(wk[1] + "; continuing without a worker")
                self.note("wk_skipped", why=wk[1])
                wk = None
        if foreground is None:
            why = "No default app set."
        else:
            fg = self.resolve(foreground, "foreground")
            if fg[0] is None:
                why = fg[1]
                self.log(why)
                fg = None
        if wk is None and fg is None:
            self.note("no_saved_apps")
            self.open_launcher(why)
            return
        self.ensure_runtime()
        # With a foreground still live (start_defaults() without quiesce()),
        # OWNED_REF names the new package's worker only just before the new
        # foreground launches: the live one runs while the worker starts
        # and must not be able to spawn that worker.
        late = self.z.occupant(FG) != 0
        self.ops += 1
        try:
            # At boot all refs are registered before the first run():
            # nothing a slow worker start does can then hold up the
            # foreground's registration. Later (start_defaults()) register()
            # waits out a pending launch.
            if wk is not None:
                self.emit("before_launch", "worker", wk[3])
                wk = self.register_saved(WORKER_REF, wk)
            if fg is not None:
                self.emit("before_launch", "foreground", fg[3])
                fg = self.register_saved(FG_REF, fg)
                if fg is not None and not late and self.register_owned(fg[3]) is not None:
                    fg = None
                if fg is None:
                    why = "The saved app could not be registered."
            if wk is not None:
                self.spawn(wk[2], WORKER_START_MS, wk[3].id)
            if fg is not None and late and self.register_owned(fg[3]) is not None:
                fg = None
                why = "The saved app could not be registered."
            if fg is not None:
                self.launch_foreground(fg[2], fg[3].id)
            else:
                self.used(FG_REF)
                self.open_launcher(why)
        finally:
            self.ops -= 1

    def register_saved(self, ref, r):
        why = self.register(ref, r[0], r[1])
        if why is None:
            return r
        self.log("%s not started: %s" % (r[2], why))
        return None

    def register_owned(self, p):
        """Points OWNED_REF at p's own worker before p's foreground
        launches. A package without a worker leaves the reference alone
        while it names no other package's worker. Returns None or the
        reason it could not be registered."""
        root, entry = owned_entry(p)
        if not entry:
            if not self.owned_ref or not self.owned_ref[1]:
                return None
        why = self.register(OWNED_REF, root, entry)
        if why is None:
            self.owned_ref = (root, entry)
        return why

    def spawn(self, label, wait_ms, pkg_id=None):
        """Starts WORKER_REF as an independent worker. True once running."""
        self.used(WORKER_REF)
        if self.z.occupant(WORKER):
            self.say("Worker slot busy: %s" % (self.wk_label or "a worker"))
            return False
        gen = self.z.spawn_worker(WORKER_REF)
        if gen <= 0:
            self.say("Worker not started (%d)" % gen)
            return False
        self.procs[WORKER] = Proc(gen, pkg_id, label, "worker")
        self.wk_gen = gen
        self.wk_label = label
        self.worker_note = "%s starting" % label
        self.note("wk_spawn", gen=gen)
        self.log("worker %s spawned as instance %d" % (label, gen))
        self.pump(wait_ms, lambda: self.z.phase(WORKER) == PHASE_RUNNING and self.z.occupant(WORKER) == gen
                  or self.stopped(WORKER, gen) is not None)
        if self.wk_gen == gen and self.z.phase(WORKER) == PHASE_RUNNING:
            self.worker_note = "%s running" % label
            self.note("wk_running", gen=gen)
            return True
        if self.stopped(WORKER, gen) is not None:
            self.say("Worker " + self.worker_note)
        return False

    def launch_foreground(self, label, pkg_id=None):
        """Launches FG_REF, replacing any foreground. True once running."""
        self.used(FG_REF)
        old = self.z.occupant(FG)
        self.next_fg = (label, pkg_id)
        gen = self.z.launch_foreground(FG_REF)
        self.note("fg_launch", gen=gen)
        if gen == 0:
            self.pump(STOP_MS, lambda: self.z.occupant(FG) not in (0, old))
            gen = self.z.occupant(FG)
            if gen in (0, old):
                self.open_launcher("%s could not replace the current app" % label)
                return False
        self.fg_gen = gen
        self.fg_label = label
        p = self.procs[FG]
        if p is None or p.gen != gen:
            self.procs[FG] = Proc(gen, pkg_id, label, "foreground")
        self.mode = "app"
        self.log("foreground %s launched as instance %d" % (label, gen))
        self.pump(FG_START_MS, lambda: self.fg_gen != gen or (
            self.z.phase(FG) == PHASE_RUNNING and self.z.occupant(FG) == gen))
        if self.fg_gen == gen and self.z.phase(FG) == PHASE_RUNNING:
            self.note("fg_running", gen=gen)
            return True
        if self.fg_gen == gen:
            # start() is still running after FG_START_MS: it keeps the
            # display; the loop takes its notice when it ends.
            self.note("fg_slow", gen=gen)
            return True
        return False

    # ---- network (S06) ----

    def read_trust(self):
        try:
            st = __import__("os").stat(TRUST_FILE)
            if st[6] > TRUST_MAX:
                self.log("%s larger than %d bytes; ignored" % (TRUST_FILE, TRUST_MAX))
                return None
            with open(TRUST_FILE, "rb") as f:
                return f.read(TRUST_MAX)
        except OSError:
            return None

    def start_network(self):
        """S06's U01 wiring, after the foreground has started: create the
        service, attach it with the trust anchor, start the join. Returns
        at once; poll() tracks the join."""
        if self.svc is not None or self.safe or self.wifi is None:
            # Running already, a safe start, or no S06 module. After
            # stop_guests() or quiesce() svc is None, so start_defaults()
            # starts it again.
            if self.wifi is None and not self.safe:
                self.net_note = "no Wi-Fi settings module"
            return
        self.note("net_start")
        try:
            import _zeniba_net
            import zeniba_net as zn
            from zeniba_net_device import Port

            _zeniba_net.init()
            self.zn = zn
            self.svc = zn.Service(Port(), self.z)
            self.wifi.attach(self.svc, self.read_trust())
            joining = self.wifi.start()
        except Exception as e:  # noqa: BLE001 - offline is a usable state
            self.svc = None
            self.net_note = "network unavailable (%s)" % type(e).__name__
            self.log(self.net_note)
            return
        self.net_note = "joining" if joining else "offline: " + self.wifi.current()["state"]
        self.log("Wi-Fi " + ("join started" if joining else "stays off (%s)" % self.wifi.current()["state"]))
        self.note("net_joining" if joining else "net_off")

    def poll_network(self):
        if self.svc is None:
            return
        try:
            self.svc.poll()
            self.wifi.poll()
        except Exception as e:  # noqa: BLE001
            self.log("network poll raised %r" % (e,))
        name = self.zn.LINK_NAMES[self.svc.link]
        if name != self.net_note:
            self.net_note = name
            self.note("link", state=name)
            self.dirty = True

    # ---- the system loop ----

    def loop(self, steps=-1):
        while steps != 0:
            if steps > 0:
                steps -= 1
            self.step()

    def _tick(self, read_input=False):
        self.poll_network()
        if read_input:
            self.input()
        if self.runtime:
            self.z.run(TICK_MS)
            self.collect()
        else:
            # Recovery or the launcher before any launch: nothing to run.
            time.sleep_ms(TICK_MS)

    def step(self):
        self._tick(read_input=True)
        if self.bounce is not None:
            self.animate()
        if self.mode in ("launcher", "recovery", "confirm") and self.dirty:
            self.draw()
        elif self.mode in self.screens and self.dirty:
            self.draw()
        if self.bright and self.mode not in BRIGHT_MODES:
            self.bright = False
            self.restore_level()
        self.check_blank()
        if self.hooks["step"]:
            self.emit("step")

    def input(self):
        if not self.board_ok:
            return
        ev = self.board.poll()
        pressed = ev[0] if ev is not None else 0
        if ev is not None:
            self.held = ev[2]
            self.last_input = _ticks()
        if self.blanked and pressed:
            # The wake press lights the panel and goes nowhere else.
            self.wake("press")
            pressed = 0
        # The mode the press was made in: a screen that a "home" hook opens
        # for this press does not also receive it.
        mode = self.mode
        if pressed & HOME and self.mode == "app" and self.runtime:
            self.z.press_home()
            self.note("home_press")
        if self.runtime:
            h = self.z.take_home()
            if h is not None:
                self.note("home_taken", gen=h)
                self.home(h)
        if mode in self.screens:
            # An extension screen gets every button, HOME included.
            if pressed and self.mode == mode:
                seq = self.screen_seq
                self.rep_key = 0
                self.screen_key(pressed)
                self.arm_repeat(mode, seq, pressed)
            elif not pressed:
                self.repeat()
            return
        if mode == "launcher" and self.mode == mode:
            # Home on the launcher itself, not the press that opened it.
            if pressed & HOME:
                self.panel = not self.panel
                self.stop_bounce()
                self.dirty = True
                return
            if self.panel:
                return
        other = pressed & ~HOME
        if not other:
            return
        if self.mode == "app":
            if self.fg_gen and self.z.phase(FG) == PHASE_RUNNING:
                self.z.post(FG, self.fg_gen, EV_BUTTONS, other)
        elif self.mode == "launcher":
            self.launcher_key(other)
        elif self.mode == "recovery":
            self.recovery_key(other)
        elif self.mode == "confirm":
            self.confirm_key(other)

    def home(self, gen):
        """A Home press has taken effect: the supervisor holds the
        foreground gen (0 if none was live). The one "home" hook may claim
        it; otherwise U01's hold-on-Home: the launcher opens."""
        p = self.procs[FG]
        if p is not None and p.gen == gen:
            p.held = True
        if self.hooks["home"] and self.emit("home", gen):
            self.note("home_handled", gen=gen)
            return
        self.open_launcher(HOME_REASON)

    def resume(self):
        """Gives the foreground the display back. A held one runs its
        queued events again and then receives EV_RESUMED, so it can redraw.
        True for any live foreground, held or not; False when none is
        live."""
        if not self.runtime:
            return False
        held = self.z.phase(FG) == PHASE_HELD
        if not self.z.resume():
            return False
        p = self.procs[FG]
        if p is not None:
            p.held = False
        self.mode = "app"
        self.reason = ""
        if held and self.fg_gen:
            self.z.post(FG, self.fg_gen, EV_RESUMED, 0)
        self.note("resumed", gen=self.fg_gen)
        return True

    def resume_row(self):
        """A on the launcher row of the foreground Home holds (the RESUME
        key): resume() brings that held instance back -- the same
        generation, its queued events first and then EV_RESUMED -- while
        the worker and every other row stay as they are. Returns True when
        the hold ended."""
        if self.resume():
            self.say("")
            return True
        self.say("Nothing to resume")
        return False

    # ---- extensions ----

    def attach_extensions(self, names=EXTENSIONS):
        """Imports each frozen extension and calls its attach(shell). Absent
        modules are skipped. A failed import or attach() is logged and what
        it registered is dropped; the boot carries on without it."""
        for name in names:
            try:
                mod = __import__(name)
            except ImportError as e:
                if "'%s'" % name not in str(e):
                    self.log("extension %s failed to import: %r" % (name, e))
                    self.note("ext_failed", name=name)
                continue
            except Exception as e:  # noqa: BLE001 - an extension never stops the boot
                self.log("extension %s failed to import: %r" % (name, e))
                self.note("ext_failed", name=name)
                continue
            self._owner = name
            try:
                mod.attach(self)
            except Exception as e:  # noqa: BLE001
                self.log("extension %s attach() raised %r; continuing without it" % (name, e))
                self.note("ext_failed", name=name)
                self.drop(name)
                continue
            finally:
                self._owner = None
            self.extensions.append(name)
            self.log("extension %s attached" % name)
            self.note("ext_attached", name=name)

    def drop(self, owner):
        """Removes every row, screen and hook an extension registered."""
        self.rows = [r for r in self.rows if r[5] != owner]
        for mode in [m for m, v in self.screens.items() if v[1] == owner]:
            del self.screens[mode]
        for event in EVENTS:
            self.hooks[event] = [h for h in self.hooks[event] if h[1] != owner]

    def add_row(self, order, label, action, detail=""):
        """A launcher row after the packages, placed by order (core: disk
        900, recovery 910). A or B on it calls action(shell, keys). detail
        is a str or detail(shell) -> str for the bottom lines."""
        if not callable(action):
            raise TypeError("action(shell, keys)")
        self.rows.append((order, self._seq, label, action, detail, self._owner))
        self._seq += 1
        self.rows.sort(key=lambda r: (r[0], r[1]))
        self.dirty = True

    def add_screen(self, mode, screen):
        """A screen the shell shows in mode: screen.draw(shell) when dirty,
        screen.key(shell, keys) for every press, HOME included."""
        if mode in CORE_MODES or mode in self.screens:
            raise ValueError("mode %r is taken" % (mode,))
        self.screens[mode] = (screen, self._owner)

    def open_screen(self, mode):
        if mode not in self.screens:
            raise ValueError("no screen %r" % (mode,))
        self.screen_seq += 1
        self.rep_key = 0
        self.mode = mode
        self.say("")
        self.note("screen", mode=mode)
        self.dirty = True
        self.draw()

    def on(self, event, fn):
        """Adds a hook. Exactly one hook may claim "home"."""
        if event not in self.hooks:
            raise ValueError("no event %r" % (event,))
        if event == "home" and self.hooks["home"]:
            raise ValueError("Home is claimed by %s" % (self.hooks["home"][0][1],))
        self.hooks[event].append((fn, self._owner))

    def emit(self, event, *args):
        """Calls each hook for event once, in registration order, on this
        loop between run() calls. An exception is logged and contained.
        Nested emits stop at depth 4. True if any hook returned true."""
        hooks = self.hooks[event]
        if not hooks or self._depth >= 4 or (self.runtime and self.z.current() is not None):
            return False
        handled = False
        self._depth += 1
        try:
            for fn, owner in list(hooks):
                t0 = _ticks()
                try:
                    r = fn(*args)
                except Exception as e:  # noqa: BLE001 - a hook never stops the shell
                    self.log("%s hook of %s raised %r" % (event, owner, e))
                    self.note("hook_error", event=event, owner=owner)
                    continue
                ms = _diff(_ticks(), t0)
                if ms > HOOK_SLOW_MS:
                    self.log("%s hook of %s took %d ms" % (event, owner, ms))
                handled = handled or bool(r)
        finally:
            self._depth -= 1
        return handled

    def screen_key(self, keys):
        try:
            self.screens[self.mode][0].key(self, keys)
        except Exception as e:  # noqa: BLE001
            return self.screen_failed(e)
        self.dirty = True

    def screen_failed(self, e):
        mode = self.mode
        self.log("screen %s raised %r" % (mode, e))
        self.note("screen_error", mode=mode)
        self.open_launcher("%s failed: %s" % (mode, type(e).__name__))

    # ---- input, idle and the backlight (SET00) ----

    def arm_repeat(self, mode, seq, pressed):
        """After a press on an extension screen: if that screen is still
        open and its `repeat` mask names the button, which is still held,
        the button repeats from REPEAT_DELAY_MS on. One button at a time."""
        if self.mode != mode or self.screen_seq != seq:
            return
        keys = pressed & self.held & REPEAT_KEYS & getattr(self.screens[mode][0], "repeat", 0)
        if keys and not keys & (keys - 1):
            self.rep_key = keys
            self.rep_mode = mode
            self.rep_seq = seq
            self.rep_at = time.ticks_add(_ticks(), REPEAT_DELAY_MS)

    def repeat(self):
        """Calls screen.key() again for the repeating button when it is due.
        Its release, a new press, a blank or another screen ends it."""
        k = self.rep_key
        if not k:
            return
        if self.mode != self.rep_mode or self.screen_seq != self.rep_seq or not self.held & k or self.blanked:
            self.rep_key = 0
            return
        now = _ticks()
        if _diff(now, self.rep_at) < 0:
            return
        # A loop pass that ran late does not produce a burst.
        self.rep_at = time.ticks_add(now, REPEAT_MS)
        self.last_input = now
        self.repeating = True
        try:
            self.screen_key(k)
        finally:
            self.repeating = False

    def touch(self):
        """Counts as wearer activity: the auto blank starts counting again."""
        self.last_input = _ticks()

    def idle_ms(self):
        """Milliseconds since the last button edge, repeat or touch()."""
        return _diff(_ticks(), self.last_input)

    def set_auto_blank(self, ms):
        """Blanks the backlight after ms of idle time; 0 turns that off."""
        if not isinstance(ms, int) or ms < 0:
            raise ValueError("auto blank ms")
        self.auto_blank_ms = ms
        self.touch()

    def keep_awake(self, owner, on=True):
        """While any owner holds it, the auto blank does not darken the
        panel, and a blanked panel lights again: for a live preview or
        work that is not tied to one screen."""
        if on and owner not in self.awake:
            self.awake.append(owner)
        elif not on and owner in self.awake:
            self.awake.remove(owner)

    def can_blank(self):
        """Whether the auto blank may darken what shows now."""
        if not self.display_ok or self.mode is None or self.mode in AWAKE_MODES or self.awake or self.deleting:
            return False
        if self.mode in self.screens:
            a = getattr(self.screens[self.mode][0], "awake", False)
            if callable(a):
                try:
                    a = a(self)
                except Exception as e:  # noqa: BLE001 - when in doubt, stay lit
                    self.log("screen %s awake() raised %r" % (self.mode, e))
                    return False
            if a:
                return False
        return True

    def check_blank(self):
        """Once per loop pass: blank after auto_blank_ms of idle time, or
        light a blanked panel again once its screen may no longer be dark."""
        if self.blanked:
            if not self.can_blank():
                self.wake("screen")
            return
        if (self.auto_blank_ms > 0 and not self.held and _diff(_ticks(), self.last_input) >= self.auto_blank_ms
                and self.can_blank()):
            self.blanked = True
            self.rep_key = 0
            self.light(0)
            self.note("auto_blank", mode=self.mode)
            self.log("auto blank in %s" % (self.mode,))
            self.emit("blank")

    def wake(self, why):
        """Lights an auto-blanked panel at the level its screen uses. The
        screen and the apps are as they were."""
        if not self.blanked:
            return
        self.blanked = False
        self.last_input = _ticks()
        self.light(BACKLIGHT_BOOT if self.mode in BRIGHT_MODES else self.wearer_level())
        self.note("wake", why=why)
        self.log("wake (%s)" % why)
        self.emit("wake", why)

    def light(self, level):
        """Sets the backlight, 0 to 255, when the display works."""
        if not self.display_ok:
            return
        try:
            self.board.backlight(level)
        except Exception as e:  # noqa: BLE001 - a dark panel is not worth a crash
            self.log("backlight(%d) raised %r" % (level, e))

    def wearer_level(self):
        return self.level if self.level else BACKLIGHT_BOOT

    def set_level(self, level):
        """The wearer's backlight level, 1 to 255, for every screen except
        recovery and disk mode. Applied at once unless the panel is blanked
        or one of those shows. restore_level() applies it again."""
        if not isinstance(level, int) or not 1 <= level <= 255:
            raise ValueError("backlight level 1-255")
        self.level = level
        if not self.blanked and not self.bright:
            self.light(level)

    def restore_level(self):
        """Puts the wearer's level back: after recovery or disk mode, and
        for an extension that changed the backlight itself."""
        if not self.blanked:
            self.light(self.wearer_level())

    def bright_screen(self):
        """Recovery, its confirmation and disk mode: BACKLIGHT_BOOT, never
        blanked."""
        self.bright = True
        self.blanked = False
        self.rep_key = 0
        self.light(BACKLIGHT_BOOT)

    # ---- processes ----

    def busy(self):
        """True while a launch, stop or deletion is in progress: the shell
        is launching or stopping (or busy_begin() is open), or a slot is
        starting or stopping. Covers every time launch_pending() is true."""
        if self.ops:
            return True
        if not self.runtime:
            return False
        return any(self.z.phase(s) in (PHASE_STARTING, PHASE_STOPPING) for s in (FG, WORKER))

    def busy_begin(self):
        """Opens a section (U03's deletion) during which busy() is true and
        the shell's own launch() and start_defaults() refuse."""
        self.deleting += 1
        self.ops += 1

    def busy_end(self):
        if self.deleting:
            self.deleting -= 1
            self.ops = max(0, self.ops - 1)

    def stop_slot(self, slot, gen, wait_ms=STOP_MS):
        """Stops instance gen in slot through the supervisor as system code
        and runs the dispatchers until the slot no longer holds it, for at
        most wait_ms. The stop is expected: its notice opens no error. A
        foreground's owned worker stops with it. True once gen is gone."""
        if not self.runtime or not gen or self.z.occupant(slot) != gen:
            return True
        self.expect(slot, gen)
        if slot == FG:
            w = self.z.occupant(WORKER)
            if w and self.z.owner(WORKER) == gen:
                self.expect(WORKER, w)
        self.ops += 1
        try:
            rc = self.z.stop(slot, gen)
            self.note("stop", slot=slot, gen=gen, rc=rc)
            if rc not in (0, STALE):
                self.log("stop of slot %d instance %d refused (%d)" % (slot, gen, rc))
                return False
            ok = self.pump(wait_ms, lambda: self.z.occupant(slot) != gen)
        finally:
            self.ops -= 1
        if not ok:
            self.log("slot %d instance %d did not stop within %d ms" % (slot, gen, wait_ms))
        return ok

    def affected(self, pkg_id):
        """[(slot, gen, why)] of the running instances of a package, the
        foreground first: its foreground, running or held, any worker that
        foreground owns, and its independent worker."""
        out = []
        if not self.runtime or pkg_id is None:
            return out
        fg = self.procs[FG]
        fg_gen = 0
        if fg is not None and fg.pkg_id == pkg_id and self.z.occupant(FG) == fg.gen:
            fg_gen = fg.gen
            out.append((FG, fg.gen, "held foreground" if self.z.phase(FG) == PHASE_HELD else "foreground"))
        w = self.z.occupant(WORKER)
        if w:
            wk = self.procs[WORKER]
            if fg_gen and self.z.owner(WORKER) == fg_gen:
                out.append((WORKER, w, "worker owned by %s" % fg.label))
            elif wk is not None and wk.gen == w and wk.pkg_id == pkg_id:
                out.append((WORKER, w, "worker"))
        return out

    def stop_package(self, pkg_id):
        """Stops everything affected(pkg_id) names through stop_slot(). True
        once none of it runs."""
        self.ops += 1
        try:
            for slot, gen, why in self.affected(pkg_id):
                if self.z.occupant(slot) == gen:
                    self.log("stopping %s of %s (instance %d)" % (why, pkg_id, gen))
                    self.stop_slot(slot, gen)
            left = self.affected(pkg_id)
        finally:
            self.ops -= 1
        self.note("stop_package", pkg=pkg_id, left=len(left))
        return not left

    def quiesce(self):
        """Stops everything (U04 sleep): both slots through stop_guests(),
        then the network service, which ends every transfer and leaves the
        association. True only with both slots verified empty and the
        network off. The stops are expected, so no error screen opens."""
        if self.runtime:
            for slot in (FG, WORKER):
                gen = self.z.occupant(slot)
                if gen:
                    self.expect(slot, gen)
        self.ops += 1
        try:
            free = self.stop_guests()
        finally:
            self.ops -= 1
        empty = not self.runtime or (not self.z.occupant(FG) and not self.z.occupant(WORKER))
        ok = free and empty and self.svc is None
        self.note("quiesced", ok=ok)
        if not ok:
            self.log("quiesce incomplete: slots %d %d, network %s" % (
                self.z.occupant(FG) if self.runtime else 0, self.z.occupant(WORKER) if self.runtime else 0,
                "off" if self.svc is None else "on"))
        return ok

    def start_defaults(self):
        """Starts the saved defaults as a boot does (U04 wake): reloads the
        selection, start_saved() and start_network(). New instances get
        higher generations than any before. After a safe (gesture) boot the
        network stays off. False, with nothing done, while a busy_begin()
        section is open; True otherwise."""
        if self.deleting:
            self.log("start_defaults refused: a deletion is in progress")
            return False
        import zeniba_settings

        sel = zeniba_settings.load()
        self.selection = sel
        self.log("defaults foreground=%r worker=%r" % (sel["foreground"], sel["worker"]))
        self.note("start_defaults")
        self.start_saved(sel["worker"], sel["foreground"])
        self.start_network()
        return True

    # ---- launcher ----

    def say(self, text, good=False):
        """The message of the launcher and of recovery. It is an error unless
        the caller says it reports a success."""
        self.message = text
        self.good = good
        self.moved = False

    def open_launcher(self, why="", good=False):
        """Opens the launcher with why it opened. good marks why as the
        result of something the wearer did."""
        self.mode = "launcher"
        self.panel = False
        self.stop_bounce()
        self.reason = why
        self.reason_good = good
        self.scan()
        self.note("launcher", why=why)
        self.dirty = True
        self.draw()

    def scan(self):
        import zeniba_packages as zp

        # The row selected on the launcher, found again by key: a delete or
        # a new folder moves the rows after it. Gone, the index stays.
        sel = self.lsel
        old = self.items[sel].key if sel < len(self.items) else None
        cat = zp.scan()
        self.catalog = cat
        items = [Item(p.label, pkg=p, key=p.name) for p in cat.packages]
        for order, seq, label, action, detail, _owner in self.rows:
            items.append(Item(label, action=action, detail=detail, order=order, key=seq))
        self.items = items
        self.page_icons = [None] * PAGE
        for i, it in enumerate(items):
            if it.key == old:
                sel = i
                break
        if sel >= len(items):
            sel = 0
        self.sel = self.lsel = sel
        self.log("launcher: %d packages (%s)%s" % (len(cat.packages), cat.state,
                                                   ", " + cat.reason if cat.reason else ""))

    @staticmethod
    def tag(p):
        fg, wk = p.can("foreground"), p.can("worker")
        if fg and wk:
            return "FG+WK"
        if fg:
            return "FG"
        if wk:
            return "WK"
        return "!"

    def detail(self, item):
        if item.pkg is None:
            d = item.detail
            if callable(d):
                try:
                    return str(d(self))
                except Exception as e:  # noqa: BLE001
                    return "detail failed: %s" % type(e).__name__
            return d
        p = item.pkg
        if p.status() == "ok":
            # The key strip says which button starts which of them.
            roles = []
            if p.can("foreground"):
                roles.append("App")
            if p.can("worker"):
                roles.append("Worker")
            where = "%s in apps/%s" % (" + ".join(roles), p.id)
            # The longest folder name just fits the two lines on its own.
            return where if len(wrap(where)) <= 2 else p.id
        return "%s: %s" % (p.status(), p.reason())

    def draw(self):
        self.dirty = False
        if self.mode == "launcher":
            self.draw_launcher()
        elif self.mode == "recovery":
            self.draw_recovery()
        elif self.mode == "confirm":
            self.draw_confirm()
        elif self.mode in self.screens:
            try:
                self.screens[self.mode][0].draw(self)
            except Exception as e:  # noqa: BLE001
                self.screen_failed(e)

    def draw_notices(self, y):
        """The launcher's standing notices from y: why it opened, and why no
        worker runs. Returns the y below them."""
        y0 = y
        if self.reason_good and self.reason:
            end = y + len(ui.fold(self.reason, 3)) * ui.LINE + 2
            ui.message(self, self.reason, True, 3, end)
            y = end + 1
        elif self.reason and self.reason != HOME_REASON:
            y = ui.paragraph(self, y, self.reason, ui.KEY, 3)
        if self.worker_note and not self.wk_gen and self.worker_note not in self.message:
            # Missing, failed to start, stopped. Together at most five
            # lines, four beside a message, so the list keeps its rows.
            left = (4 if self.message else 5) - (y - y0) // ui.LINE
            y = ui.paragraph(self, y, "Worker: " + self.worker_note, rows=min(3, left))
        return y + 1 if y != y0 else y

    def draw_launcher(self):
        if self.panel and self.items:
            return self.draw_panel()
        n = len(self.items)
        pages = max(1, (n + PAGE - 1) // PAGE)
        # A Home press is routine, so it goes beside the name, not in a row.
        ui.screen(self, "ZenibaOS Home" if self.reason == HOME_REASON else "ZenibaOS",
                  "PAGE %d/%d" % (self.sel // PAGE + 1, pages))
        if self.top != self.sel - self.sel % PAGE:
            self.page_icons = [None] * PAGE
        self.top = self.sel - self.sel % PAGE
        for i in range(self.top, min(n, self.top + PAGE)):
            self.draw_cell(i - self.top, self.items[i], i == self.sel)
        if n:
            it = self.items[self.sel]
            tag = "" if it.pkg is None else self.tag(it.pkg)
            room = ui.COLS - (len(tag) + 1 if tag else 0)
            self.text(ui.X, NAME_Y, ui.clip(">" + it.label, room), ui.TEXT)
            if tag:
                self.text(ui.right_x(tag), NAME_Y, tag, ui.SOFT)
        # A message is about the entry it was said on. The panel keeps it.
        message = "" if self.moved else self.message
        end = ui.message(self, message, self.good, 3, ui.KEYS_Y - 1)
        if n:
            self.draw_note(self.items[self.sel], message, end)
            ui.keys(self, self.launcher_keys(self.items[self.sel]))
        self.present()

    def start_bounce(self):
        """Starts the selected icon's hop again, unless Home motion is off."""
        self.bounce = _ticks() if _home_motion() else None
        self.bounce_dy = 0

    def stop_bounce(self):
        self.bounce = None
        self.bounce_dy = 0

    def animate(self):
        """Once per loop pass while an icon hops: redraws when its offset
        changes. Leaving the grid ends the hop."""
        if self.blanked or self.mode != "launcher" or self.panel:
            return self.stop_bounce()
        ms = _diff(_ticks(), self.bounce)
        dy = 0
        if ms >= BOUNCE_MS:
            self.bounce = None
        else:
            for at, offset in BOUNCE:
                if ms >= at:
                    dy = offset
        if dy != self.bounce_dy:
            self.bounce_dy = dy
            self.dirty = True

    def draw_cell(self, cell, item, selected):
        """One grid cell: the icon, in a focus frame when selected. The icon
        is cached for the visible page."""
        import zeniba_icons

        x = cell % GRID_COLS * CELL_W + 12
        y = GRID_Y + cell // GRID_COLS * CELL_H
        if selected:
            self.fill(x, y, 30, 28, ui.FOCUS)
            self.fill(x + 2, y + 2, 26, 24, ui.CANVAS)
        p = item.pkg
        icon = self.page_icons[cell]
        if icon is None:
            icon = zeniba_icons.system(item.order) if p is None else zeniba_icons.package(p)
            self.page_icons[cell] = icon
        top = y + 2 + (self.bounce_dy if selected else 0)
        zeniba_icons.draw(self, icon, x + 3, top)
        if p is not None and p.status() != "ok":
            zeniba_icons.draw(self, zeniba_icons.warning(), x + 3, top)

    def draw_note(self, item, message, end):
        """Below the name and above end: why the selected package cannot
        run, else why the launcher opened and why no worker runs, else the
        selected entry's detail."""
        y = NOTE_Y
        lines = (end - y) // ui.LINE
        if lines < 1:
            return
        if item.pkg is not None and item.pkg.status() != "ok":
            ui.paragraph(self, y, self.detail(item), ui.KEY, lines)
            return
        if self.reason_good and self.reason:
            ui.message(self, self.reason, True, lines, end)
            return
        if self.reason and self.reason != HOME_REASON:
            y = ui.paragraph(self, y, self.reason, ui.KEY, lines)
        left = (end - y) // ui.LINE
        if left and self.worker_note and not self.wk_gen and self.worker_note not in message:
            y = ui.paragraph(self, y, "Worker: " + self.worker_note, rows=left)
        if y == NOTE_Y:
            ui.paragraph(self, y, self.detail(item), rows=min(2, lines))

    def draw_panel(self):
        """Home on the grid: the worker and the link, the launcher's notices
        and message in full, and the selected entry's detail."""
        it = self.items[self.sel]
        ui.screen(self, it.label, "STATUS")
        wk = self.wk_label if self.wk_gen else "-"
        # The longest names of the two that fit the line.
        for w, net in (("Worker:", "Net:"), ("Worker:", "N:"), ("W:", "N:")):
            if len(w) + len(wk) + 1 + len(net) + len(self.net_note) <= ui.COLS:
                break
        wk = w + wk
        ui.status(self, wk, ui.clip(net + self.net_note, max(12, ui.COLS - 1 - len(wk))))
        y = self.draw_notices(ui.BODY_Y)
        space = (ui.DETAIL_Y - 3 - y) // ui.LINE
        ui.message(self, self.message, self.good, max(1, min(3, space)))
        ui.paragraph(self, ui.DETAIL_Y, self.detail(it))
        ui.keys(self, (("HOME", "BACK"),))
        self.present()

    def launcher_keys(self, item):
        """What A, B and C do for the selected row. B is dim while a worker
        holds the slot: the shell would refuse it. A reads RESUME on the row
        of the foreground Home holds: A there resumes that held instance
        instead of launching a new one."""
        p = item.pkg
        out = []
        if p is None:
            out.append(("A", "SELECT"))
        else:
            if p.can("foreground"):
                out.append(("A", "RESUME") if self.held_row(item) else ("A", "OPEN"))
            if p.can("worker"):
                out.append(("B", "BUSY", False) if self.wk_gen else ("B", "WORKER"))
        out.append(("C", "RESCAN"))
        return out

    def held_row(self, item):
        """True when item is the row of the foreground the supervisor holds:
        its package is the held one, its Proc is still the supervisor's
        occupant and the phase is HELD. A on such a row resumes that held
        instance (resume_row()) instead of launching a new one; every other
        row keeps OPEN."""
        p = self.procs[FG]
        return (self.runtime and p is not None and p.pkg_id is not None
                and item.pkg is not None and item.pkg.id == p.pkg_id
                and self.z.occupant(FG) == p.gen and self.z.phase(FG) == PHASE_HELD)

    def launcher_key(self, keys):
        n = len(self.items)
        if keys & UP:
            self.sel = self.lsel = (self.sel - 1) % n
            self.moved = True
            self.start_bounce()
        elif keys & DOWN:
            self.sel = self.lsel = (self.sel + 1) % n
            self.moved = True
            self.start_bounce()
        elif keys & C:
            self.scan()
        elif keys & (A | B):
            it = self.items[self.sel]
            if it.pkg is None:
                return self.run_row(it, keys)
            if self.deleting:
                self.say("Busy; try again")
            elif keys & A and self.held_row(it):
                self.resume_row()
            else:
                self.launch(it.pkg, "foreground" if keys & A else "worker")
        self.dirty = True

    def run_row(self, it, keys):
        try:
            return it.action(self, keys)
        except Exception as e:  # noqa: BLE001 - an extension row never stops the shell
            self.log("row %s raised %r" % (it.label, e))
            self.note("row_error", label=it.label)
            self.say(("%s failed" % it.label)[:COLS])
            self.dirty = True
            return False

    def launch(self, pkg, role):
        """Launches one role of a listed package through the supervisor.
        False, with nothing done, while a busy_begin() section is open."""
        if self.deleting:
            self.log("launch of %s refused: a deletion is in progress" % (pkg.id,))
            return False
        self.ops += 1
        try:
            return self._launch(pkg, role)
        finally:
            self.ops -= 1

    def _launch(self, pkg, role):
        import zeniba_packages as zp

        self.say("")
        if pkg.id is None:
            self.say("Rename this folder")
            return False
        # Checked again now: the scan may be older than the volume.
        p = zp.find(pkg.id)
        try:
            root, entry = p.launch(role)
        except ValueError as e:
            why = e.args[0] if e.args else p.status()
            self.say(why[:60])
            self.log("launch refused: %s %s: %s" % (pkg.id, role, why))
            return False
        self.ensure_runtime()
        if role == "worker" and self.z.occupant(WORKER):
            self.say("Worker slot busy: %s" % (self.wk_label or "worker"))
            return False
        self.emit("before_launch", role, p)
        why = self.register(FG_REF if role == "foreground" else WORKER_REF, root, entry)
        if why is None and role == "foreground":
            why = self.register_owned(p)
            if why is not None:
                self.used(FG_REF)
        if why is not None:
            self.say(why)
            return False
        self.log("launch %s %s from %s/%s" % (role, p.id, root, entry))
        self.note("launch", name=p.id, role=role)
        if role == "worker":
            ok = self.spawn(p.label, WORKER_START_MS, p.id)
            if ok:
                self.say("Worker %s running" % p.label, True)
            self.dirty = True
            return ok
        self.reason = ""
        return self.launch_foreground(p.label, p.id)

    # ---- stopping, disk mode ----

    def stop_guests(self):
        """Stops both slots through the supervisor, gives them STOP_MS to
        empty, then shuts the network service down. True only when both
        slots are free and the network is off. If a slot is occupied, leave
        the network running. If shutdown raises, retain the service so the
        next stop can retry it. On False the caller must leave the volume
        alone (S03, S05). Without a runtime, only the network is stopped."""
        fg = wk = 0
        if self.runtime:
            for slot in (FG, WORKER):
                gen = self.z.occupant(slot)
                if gen:
                    self.z.stop(slot, gen)
            self.pump(STOP_MS, lambda: not self.z.occupant(FG) and not self.z.occupant(WORKER))
            fg, wk = self.z.occupant(FG), self.z.occupant(WORKER)
        free = not fg and not wk
        if free and self.svc is not None:
            try:
                self.svc.shutdown()
            except Exception as e:  # noqa: BLE001
                self.log("network shutdown raised %r; retry required" % (e,))
            else:
                self.svc = None
                self.net_note = "off"
        self.note("stopped_all", fg=fg, wk=wk, net=self.svc is None)
        if not free:
            self.log("apps did not stop within %d ms (foreground %d, worker %d)" % (STOP_MS, fg, wk))
        return free and self.svc is None

    def stop_all(self):
        """The stop for zeniba_disk.request(): stop_guests(), raising
        OSError(EBUSY) when shutdown is incomplete, so request() releases
        nothing and does not reset."""
        if not self.stop_guests():
            self.reason = "An app did not stop; USB disk mode was refused."
            self.reason_good = False
            if not self.runtime or (not self.z.occupant(FG) and not self.z.occupant(WORKER)):
                self.reason = "Network shutdown failed; USB disk mode was refused."
            raise OSError(EBUSY, self.reason)

    def disk_request(self):
        try:
            import zeniba_disk as zd
        except ImportError:
            self.say("No USB disk mode")
            return False
        self.draw_disk("Stopping apps and restarting as a USB drive...")
        self.note("disk_request")
        try:
            zd.request(stop=self.stop_all, log=print)
        except OSError as e:
            self.log("USB disk mode refused: %r" % (e,))
            self.note("disk_refused")
        self.say("USB disk mode refused")
        self.dirty = True
        return False

    # ---- recovery ----

    def open_recovery(self, why):
        import zeniba_storage as zs

        self.mode = "recovery"
        self.reason = why
        self.bright_screen()
        items = []
        if not zv.disk_owned():
            if zv.needs_recovery():
                items.append(("Retry the app volume", "retry"))
            items.append(("USB disk mode", "disk"))
            items.append(("Format the app volume", "format_public"))
        if zs.private_state()[0] == zs.UNMOUNTED:
            items.append(("Format settings volume", "format_private"))
        items.append(("Open the launcher", "launcher"))
        self.recovery_items = items
        self.sel = 0
        self.note("recovery", why=why)
        self.dirty = True
        self.draw()

    def draw_recovery(self):
        n = len(self.recovery_items)
        ui.screen(self, "RECOVERY", ui.position(self.sel, n), ui.KEY)
        y = 14
        if self.reason:
            y = ui.paragraph(self, y, self.reason, ui.KEY) + 1
        rep = zv.report()
        for name, key in (("App volume", "public"), ("Settings", "private")):
            why = rep[key + "_reason"]
            y = ui.paragraph(self, y, "%s: %s%s" % (name, rep[key], ", " + why if why else ""),
                             ui.SOFT if rep[key] in (zv.MOUNTED, "formatted") else ui.TEXT)
        y += 2
        end = ui.message(self, self.message, self.good, bottom=ui.KEYS_Y - 1)
        rows = max(1, (end - y) // ui.ROW)
        top = ui.window(self.sel, 0, n, rows)
        for i in range(top, min(n, top + rows)):
            ui.row(self, y, self.recovery_items[i][0], selected=i == self.sel)
            y += ui.ROW
        ui.keys(self, (("A", "SELECT"),))
        self.present()

    def recovery_key(self, keys):
        import zeniba_recovery as zr

        n = len(self.recovery_items)
        if keys & UP:
            self.sel = (self.sel - 1) % n
        elif keys & DOWN:
            self.sel = (self.sel + 1) % n
        elif keys & A:
            action = self.recovery_items[self.sel][1]
            self.note("recovery_action", action=action)
            if action == "retry":
                state = zr.retry(log=print)
                if not zv.needs_recovery():
                    self.say("")
                    return self.open_launcher("App volume mounted.", True)
                self.say("app volume: %s" % state[0])
                return self.open_recovery(self.reason)
            if action == "disk":
                # The same stop as from the launcher, with or without a
                # runtime: the network started at boot is shut down too.
                return self.disk_request()
            elif action in ("format_public", "format_private"):
                self.confirm = action
                self.mode = "confirm"
                self.presses = 0
            elif action == "launcher":
                return self.open_launcher(self.reason)
        self.dirty = True

    def draw_confirm(self):
        public = self.confirm == "format_public"
        ui.screen(self, "ERASE?", "%d/3" % self.presses, ui.DANGER)
        self.text(ui.X, 18, "APP VOLUME" if public else "SETTINGS", ui.DANGER, 2)
        y = ui.paragraph(self, 37, "This erases every file on the %s." % (
            "app volume (apps, assets, Wi-Fi file)" if public else "settings volume (boot apps, device preferences)"),
            ui.TEXT, 3, 9)
        # One block per press, filled as they come.
        for i in range(3):
            self.fill(ui.X + i * 53, 69, 50, 8, ui.DANGER if i < self.presses else ui.RULE)
            if i >= self.presses:
                self.fill(ui.X + i * 53 + 1, 70, 48, 6, ui.CANVAS)
        ui.paragraph(self, 82, "Press B three times to erase. A, C, UP or DOWN cancels.",
                     ui.KEY, 3, 9)
        ui.keys(self, (("A", "CANCEL"), ("B", "ERASE %d/3" % (self.presses + 1))), danger="B")
        self.present()

    def confirm_key(self, keys):
        import zeniba_recovery as zr
        import zeniba_storage as zs

        if keys != B:
            self.note("confirm_cancelled")
            self.say("Cancelled; nothing was written.", True)
            return self.open_recovery(self.reason)
        self.presses += 1
        self.dirty = True
        if self.presses < 3:
            return
        if self.confirm == "format_public":
            # S03: every guest stopped and every public file closed first.
            why = self.reason
            if not self.stop_guests():
                self.note("format_refused")
                if not self.runtime or (not self.z.occupant(FG) and not self.z.occupant(WORKER)):
                    return self.open_recovery("Network shutdown failed, so nothing was erased.")
                self.say("Apps did not stop; refused")
                return self.open_recovery("An app did not stop, so nothing was erased.")
            self.reason = why
        phrase = zv.CONFIRM if self.confirm == "format_public" else zs.CONFIRM
        fn = zr.format_public if self.confirm == "format_public" else zr.format_private
        state = fn(read=lambda _p: phrase, log=print)
        self.note("formatted", target=self.confirm, state=state)
        # A state, or a word when the format was refused before it began.
        got = state if isinstance(state, str) else state[0]
        if got != (zv.MOUNTED if self.confirm == "format_public" else zs.FORMATTED):
            # It may have erased part of the volume: say only that it failed.
            self.say("%s format failed: %s" % ("App volume" if self.confirm == "format_public" else "Settings", got))
            return self.open_recovery(self.reason)
        self.say("")
        if self.confirm == "format_public":
            return self.open_launcher("Formatted. Copy apps over USB disk mode.", True)
        # The private volume holds the boot selection and the device
        # preferences (SET01).
        if not zv.needs_recovery():
            return self.open_launcher("Boot apps and preferences erased. Apps kept.", True)
        self.say("Boot apps and preferences erased.", True)
        return self.open_recovery(self.reason)


def main():
    sh = Shell()
    sh.boot()
    sh.loop()
