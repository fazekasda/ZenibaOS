# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS U02: the process manager and the Home hook, a shell extension
# frozen into the U02 image (docs/process-manager.md). zeniba_shell imports
# it on an ordinary boot and calls attach(shell), which adds:
#
#   100 "Processes"  both slots: name, generation, phase, the worker's
#                    owner and the events queued for a held foreground.
#                    B stops the selected slot with stop_slot(), so the
#                    stop is expected and opens no error screen; stopping
#                    a foreground also stops the worker it owns. A on a
#                    held foreground resumes it with resume().
#   on("notice")     a notice can change what the screen shows (a queued
#                    count, a phase), so while the screen is up the hook
#                    marks it dirty and the next loop step redraws it. Any
#                    other mode ignores notices.
#   on("home")       the one Home hook. U02 ships pause/resume: the
#                    supervisor already holds the foreground when the hook
#                    runs; the hook records queue figures and the last heap
#                    sample without walking the heap, and returns
#                    False, so the shell opens the launcher and the app
#                    stays held (paused) until A on it here.
#
# Everything runs on the shell's loop between run() calls.
import zeniba_ui as ui

ROW_PROCS = 100
MODE = "procs"
FG = 0
WORKER = 1
PHASE_HELD = 3
PHASES = ("free", "starting", "running", "held", "stopping")
MEASURE_MAX = 16

A = 0x10
B = 0x08
C = 0x04
UP = 0x02
DOWN = 0x01
HOME = 0x20

# One entry per Home press that took effect, the newest last.
MEASURE = []


def phase_name(n):
    return PHASES[n] if 0 <= n < len(PHASES) else "?%d" % n


def owner_text(sh, p):
    """Who owns a worker: "owned by <label>" or "independent"."""
    if p.owner_gen:
        fg = sh.procs[FG]
        label = fg.label if fg is not None and fg.gen == p.owner_gen else "#%d" % p.owner_gen
        return "owned by %s" % label
    return "independent"


def live(sh, slot):
    """The Proc in slot if the supervisor still has that instance there."""
    p = sh.procs[slot]
    gen = sh.z.occupant(slot) if sh.runtime else 0
    return p if p is not None and gen and p.gen == gen else None


def describe(sh, slot):
    """(name, gen, state) of one slot: tag and label; "#<generation>", ""
    for a free slot; then the phase with the owner (worker) or the queued
    event count (foreground)."""
    tag = "FG" if slot == FG else "WK"
    p = live(sh, slot)
    if p is None:
        return ("%s -" % tag, "", "free")
    state = phase_name(sh.z.phase(slot))
    if slot == WORKER:
        state += " " + owner_text(sh, p)
    else:
        q = sh.z.queued(FG)
        if q:
            state += " q%d" % q
    return ("%s %s" % (tag, p.label or p.pkg_id or "?"), "#%d" % p.gen, state)


def measure(sh, gen):
    """Records what the launcher opens with after a Home press: the held
    generation, its phase and queued events, the S01 IPC counters and the
    heap. Returns the record.

    It walks no heap (HF13). On the badge gc.mem_free() and gc.mem_alloc()
    each walk the allocation table of the 8 MB heap, about 46 ms a call,
    and gc.collect() takes 6 to 12 ms more; the hook may take 20 ms. One
    stats() call gives the IPC counters and the runtime's last heap
    sample (HF14): alloc is heap_used and free is heap_total - heap_used.
    The sample can be up to about 2 s old and counts garbage not yet
    collected. Without the runtime there is no sample, and free and alloc
    are 0."""
    st = sh.z.stats() if sh.runtime else None
    used = st["heap_used"] if st else 0
    m = {
        "gen": gen,
        "phase": sh.z.phase(FG) if sh.runtime else 0,
        "queued": sh.z.queued(FG) if sh.runtime else 0,
        "ipc": tuple(st["ipc"]) if st else (),
        "free": st["heap_total"] - used if st else 0,
        "alloc": used,
    }
    MEASURE.append(m)
    if len(MEASURE) > MEASURE_MAX:
        MEASURE.pop(0)
    sh.log("procman: Home gen=%d queued=%d free=%d alloc=%d" % (gen, m["queued"], m["free"], m["alloc"]))
    return m


def home(sh, gen):
    """The "home" hook. The supervisor holds foreground gen (0 if none was
    live) and no callback of it is running. Pause: record, leave it held,
    and let the shell open the launcher."""
    measure(sh, gen)
    return False


def notice(sh, n):
    """The "notice" hook: a STOPPED or STARTED notice changes what the
    Processes screen shows. Mark it dirty so the shell redraws it on its
    next step; in any other mode the notice is the launcher's, not this
    screen's, and nothing happens here."""
    if sh.mode == MODE:
        sh.dirty = True


def stop(sh, slot):
    """Stops the occupant of slot through the supervisor (stop_slot()).
    Returns the message to show and whether it reports a success."""
    gen = sh.z.occupant(slot) if sh.runtime else 0
    if not gen:
        return "Nothing to stop", False
    ok = sh.stop_slot(slot, gen)
    return ("Stopped #%d" if ok else "#%d did not stop") % gen, ok


def resume_held(sh):
    """Resumes the foreground only if Home holds it. Returns the message
    to show; "" once resumed (the app is in front again)."""
    if not sh.runtime or sh.z.phase(FG) != PHASE_HELD:
        return "Not held"
    return "" if sh.resume() else "Nothing to resume"


class ProcScreen:
    """UP/DOWN select FG or WK, B stops it, A resumes a held FG, HOME or C
    returns to the launcher."""

    def __init__(self):
        self.sel = FG
        self.message = ""
        self.good = False  # message reports a success

    def draw(self, sh):
        held = sh.runtime and sh.z.phase(FG) == PHASE_HELD
        ui.screen(sh, "PROCESSES", ui.position(self.sel, 2))
        ui.status(sh, "Slot", "Instance")
        y = ui.BODY_Y + 1
        for slot in (FG, WORKER):
            name, gen, state = describe(sh, slot)
            ui.row(sh, y, name, gen, slot == self.sel, tag_color=ui.FOCUS)
            # The state may name the owner, so it gets a second line.
            ui.paragraph(sh, y + 11, state, pitch=9, indent=1)
            y += 33
        ui.message(sh, self.message, self.good, bottom=ui.KEYS_Y - 1)
        keys = []
        if self.sel == FG and held:
            keys.append(("A", "RESUME"))
        if live(sh, self.sel) is not None:
            keys.append(("B", "STOP"))
        keys += [("C", "BACK"), ("HOME", "BACK")] if len(keys) < 2 else [("C", "BACK")]
        ui.keys(sh, keys)
        sh.present()

    def key(self, sh, keys):
        if keys & (HOME | C):
            return sh.open_launcher("")
        if keys & (UP | DOWN):
            self.sel = WORKER if self.sel == FG else FG
            self.message = ""
        elif keys & B:
            self.message, self.good = stop(sh, self.sel)
        elif keys & A:
            self.good = False
            self.message = resume_held(sh) if self.sel == FG else "Select FG to resume"


_SCREEN = ProcScreen()


def _open(sh, keys):
    _SCREEN.sel = FG
    _SCREEN.message = ""
    sh.open_screen(MODE)


def _detail(sh):
    return "; ".join(" ".join(describe(sh, s)[:2]).rstrip() for s in (FG, WORKER))


def attach(sh):
    del MEASURE[:]
    sh.add_screen(MODE, _SCREEN)
    sh.add_row(ROW_PROCS, "Processes", _open, _detail)
    sh.on("home", lambda gen: home(sh, gen))
    sh.on("notice", lambda n: notice(sh, n))
