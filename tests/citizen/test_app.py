# SPDX-License-Identifier: Apache-2.0
"""The citizen badge's screens, buttons and timer, on doubles for the
firmware modules (_zeniba, _zeniba_board, time) and for the package modules
other tasks own (cart, cqr, escape, runner, circuit)."""
import importlib.util
import json
import os
import sys
import types
import unittest

APP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "apps", "citizen")
A, B, C, UP, DOWN = 0x10, 0x08, 0x04, 0x02, 0x01
BUTTONS, RESUMED = 0x4201, 0x4202
WRAP = 1 << 30  # time.ticks_ms() on the badge
DOUBLES = ("_zeniba", "_zeniba_board", "cart", "cqr", "escape", "runner", "circuit", "settings")

REAL = {}


def setUpModule():
    REAL.update((name, sys.modules[name]) for name in DOUBLES if name in sys.modules)


def tearDownModule():
    # Tests of the real modules may follow in the same process.
    for name in DOUBLES:
        sys.modules.pop(name, None)
    sys.modules.update(REAL)


CONTACTS = [
    ("Email", "mailto:pixel@example.org"),
    ("GitHub", "https://github.com/pixel"),
    ("Signal", "https://signal.me/#p/+4915112345678"),
    ("Discord", "https://discord.gg/AbC"),
    ("Telegram", "https://t.me/pixel"),
    ("Matrix", "https://matrix.to/#/@pixel:example.org"),
    ("Instagram", "https://www.instagram.com/pixel_40.c3/"),
]


class Game:
    """One double for the three games: it records what the app calls."""

    name = None
    made = []
    outcome = None

    def __init__(self, level, seed):
        self.level, self.seed, self.log = level, seed, []
        Game.outcome = None
        Game.made.append(self)

    def press(self, mask):
        self.log.append(("press", mask))

    def advance(self, ms):
        assert self.name == "runner", "only the runner moves by itself"
        self.log.append(("advance", ms))

    def draw(self, board):
        board.fill(0, 0, 160, 120, 0)
        board.ops.append(("game", self.name))

    def result(self):
        return Game.outcome


class Badge:
    """The app on a virtual clock, with the firmware calls it makes."""

    def __init__(self, contacts=7, topics=("ONE", "TWO"), motion=True, raw=None, now=WRAP - 5000, **options):
        self.now = now
        self.timers = {}
        self.next = 1
        self.queue = 0  # events that wait behind the one being delivered
        self.ops, self.shown, self.frames = [], [], 0
        self.busy = False
        self.timeouts = 0
        self.waits = 0  # drawing calls that had to wait for the last frame
        self.fits = options.get("fits", True)
        self.qr = options.get("qr", True)
        self.qr_ms = options.get("qr_ms", 0)
        Game.made, Game.outcome = [], None
        if raw is None:
            raw = json.dumps({
                "name": "PIXEL", "topics": list(topics), "motion": motion,
                "contacts": [{"service": s, "enabled": True, "payload": p} for s, p in CONTACTS[:contacts]],
            }).encode()
        self.raw = raw
        for name in DOUBLES:
            sys.modules.pop(name, None)
        mods = {
            "_zeniba": dict(read=self.read, after=self.after, cancel=self.cancel,
                             queued=lambda slot: self.queue),
            "_zeniba_board": dict(WIDTH=160, HEIGHT=120, fill=self.fill, text=self.text, present=self.present,
                                  ready=lambda: not self.busy, ops=self.ops),
            "cart": dict(fits=lambda name: self.fits, card=self.card, quiet=self.quiet),
            "cqr": dict(draw=self.code),
        }
        for name in ("escape", "runner", "circuit"):
            if name not in options.get("without", ()):
                mods[name] = dict(Game=type("Game", (Game,), {"name": name}))
        for name, names in mods.items():
            m = sys.modules[name] = types.ModuleType(name)
            m.__dict__.update(names)
        for name in options.get("without", ()):
            sys.modules[name] = None  # the import fails, also where the real module is installed
        sys.path.insert(0, APP_DIR)
        try:
            spec = importlib.util.spec_from_file_location("citizen_main", os.path.join(APP_DIR, "main.py"))
            self.main = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.main)
        finally:
            sys.path.remove(APP_DIR)
        self.main.time = types.SimpleNamespace(
            ticks_ms=lambda: self.now % WRAP,
            ticks_add=lambda t, ms: (t + ms) % WRAP,
            ticks_diff=lambda a, b: (a - b + WRAP // 2) % WRAP - WRAP // 2)
        self.main.start((0, 1))

    # _zeniba
    def read(self, name):
        assert name == "settings.json"
        if isinstance(self.raw, Exception):
            raise self.raw
        return self.raw

    def after(self, ms, callback, period=None):
        assert 0 <= ms <= 2000000
        handle, self.next = self.next, self.next + 1
        self.timers[handle] = [self.now + ms, callback, period]
        assert len(self.timers) == 1, "one timer at a time"
        return handle

    def cancel(self, handle):
        assert self.queue == 0, "a queued event could belong to this timer"
        return self.timers.pop(handle, None) is not None

    # _zeniba_board: drawing waits for the last frame, or times out.
    def wait(self):
        if self.timeouts:
            self.timeouts -= 1
            raise OSError(110)
        self.waits += self.busy
        self.busy = False

    def fill(self, x, y, w, h, color):
        self.wait()
        assert 0 <= color <= 0xFFFF
        if (x, y, w, h) == (0, 0, 160, 120):
            del self.ops[:]

    def text(self, x, y, s, scale, color):
        self.wait()
        assert x >= 0 and x + (len(s) * 6 - 1) * scale <= 160 and 0 <= y <= 120 - 7 * scale, (x, y, s)
        assert 0 <= color <= 0xFFFF
        self.ops.append(s)

    def present(self, vsync=False):
        if self.busy:
            return 1
        self.shown = list(self.ops)
        self.frames += 1
        return 0

    # cart and cqr
    def card(self, board, name, topic, frame, key):
        board.fill(0, 0, 160, 120, 0)
        self.ops.append(("card", name, topic, frame))
        self.key = key

    def quiet(self, board, name):
        self.ops.append(("quiet", name))

    def code(self, board, payload):
        self.now += self.qr_ms
        self.ops.append(("code", payload))
        if isinstance(self.qr, Exception):
            raise self.qr
        return self.qr

    # the wearer
    def press(self, *masks):
        for mask in masks:
            self.main.on_event((0, 1), BUTTONS, mask)

    def deliver(self, *events):
        """Events that were queued together: a mask, RESUMED or "timer"."""
        for i, event in enumerate(events):
            self.queue = len(events) - 1 - i
            if event == "timer":
                self.fire(next(iter(self.timers)))
            elif event == RESUMED:
                self.main.on_event((0, 1), RESUMED, 0)
            else:
                self.main.on_event((0, 1), BUTTONS, event)

    def fire(self, handle):
        _, callback, period = self.timers[handle]
        if period is None:
            del self.timers[handle]
        else:
            self.timers[handle][0] = self.now + period
        callback((0, 1), handle)

    def run(self, ms):
        end = self.now + ms
        while self.timers:
            due, handle = min((t[0], h) for h, t in self.timers.items())
            if due > end:
                break
            self.now = max(self.now, due)
            self.fire(handle)
        self.now = max(self.now, end)

    def screen(self):
        """What the panel shows, as one word and its subject."""
        first = self.shown[0] if self.shown else None
        if isinstance(first, tuple):
            return first[:2] if first[0] != "card" else ("card", first[2])
        return ("text", first)


HIDDEN = ("quiet", "PIXEL")
PICKER = ("text", "GAMES")


class Name(unittest.TestCase):
    def test_launch_and_topics(self):
        b = Badge()
        self.assertEqual(b.shown, [("card", "PIXEL", "ONE", 0)])
        b.press(A)
        self.assertEqual(b.screen(), ("card", "TWO"))
        b.press(A)
        self.assertEqual(b.screen(), ("card", "ONE"))

    def test_no_topics(self):
        b = Badge(topics=(), motion=False)
        b.press(A)
        self.assertEqual((b.shown, b.frames), ([("card", "PIXEL", None, 0)], 1))

    def test_motion(self):
        b = Badge(topics=("ONE",))
        frames = []
        for _ in range(41):
            b.run(125)
            frames.append(b.shown[0][3])
        self.assertEqual(frames, list(range(1, 40)) + [0, 1])
        still = Badge(motion=False)
        self.assertEqual(still.timers, {})

    def test_busy_panel_skips_the_frame(self):
        b = Badge()
        b.busy = True
        b.run(250)
        self.assertEqual(b.frames, 1)
        b.busy = False
        b.run(125)
        self.assertEqual((b.frames, b.shown[0][3]), (2, 3))

    def test_only_buttons_and_resume_matter(self):
        b = Badge(motion=False)
        for kind in (0x4210, 0x4220, 1):
            b.main.on_event((0, 1), kind, A)
        self.assertEqual(b.frames, 1)


class Contact(unittest.TestCase):
    def codes(self, b, *masks):
        out = []
        for mask in masks:
            b.press(mask)
            out.append(b.screen())
        return out

    def test_carousel(self):
        code = [("code", p) for _, p in CONTACTS]
        b = Badge()
        self.assertEqual(self.codes(b, UP), [code[0]])
        self.assertIn("1/7", b.shown)
        b.press(A)
        self.assertEqual(self.codes(b, DOWN, DOWN, DOWN, DOWN, DOWN, DOWN, DOWN, UP),
                         code[1:] + [code[0], code[-1]])
        for back in (A, B):
            b.press(back)
            self.assertEqual(b.screen(), ("card", "ONE"))
            b.press(UP)

    def test_example_contacts_are_opt_in(self):
        with open(os.path.join(APP_DIR, "../../docs/40c3-badge.example.json"), "rb") as f:
            config = json.load(f)
        for key in (UP, DOWN):
            b = Badge(raw=json.dumps(config).encode())
            card = b.screen()
            b.press(key)
            self.assertEqual(b.screen(), ("card", "ENABLE A VALID CONTACT IN SETTINGS.JSON"))
            self.assertEqual(b.key, "A BACK")
            b.press(A)
            self.assertEqual((b.screen(), b.key), (card, "A TOPIC"))
            b.press(key)
            b.press(B)  # leaving the card drops the hint
            b.press(A)
            self.assertEqual(b.screen(), card)
        config["contacts"][0]["enabled"] = True
        b = Badge(raw=json.dumps(config).encode())
        self.assertEqual(self.codes(b, UP, DOWN), [("code", config["contacts"][0]["payload"])] * 2)

    def test_hint_goes_away_by_itself(self):
        for motion in (True, False):
            b = Badge(contacts=0, motion=motion)
            b.press(UP)
            self.assertEqual(b.key, "A BACK")
            b.run(4900)
            self.assertEqual(b.key, "A BACK", motion)
            b.run(200)
            self.assertEqual(b.key, "A TOPIC", motion)
            if not motion:
                self.assertFalse(b.timers, "a still card waits for nothing again")

    def test_none_one_and_two(self):
        b = Badge(contacts=0)
        b.press(UP, DOWN)
        self.assertEqual(b.screen()[0], "card")
        for first in (UP, DOWN):
            b = Badge(contacts=1)
            self.assertEqual(self.codes(b, first, UP, DOWN), [("code", CONTACTS[0][1])] * 3)
        b = Badge(contacts=2)
        self.assertEqual(self.codes(b, DOWN, DOWN), [("code", CONTACTS[1][1]), ("code", CONTACTS[0][1])])

    def test_labels(self):
        b = Badge()
        for service, label in (("Email", ["EMAIL"]), ("GitHub", ["GITHUB"]), ("Signal", ["SIGNAL"]),
                               ("Discord", ["DIS-", "CORD"]), ("Telegram", ["TELE-", "GRAM"]), ("Matrix", ["MATRIX"]),
                               ("Instagram", ["INSTA-", "GRAM"])):
            b.press(UP if service == "Email" else DOWN)
            self.assertEqual(b.shown[1:1 + len(label)], label)
            self.assertIn("A BACK", b.shown)

    def test_failed_code_leaves_no_part_of_it(self):
        for qr, text in ((False, "LINK TOO LONG FOR A CODE"), (MemoryError(), "NO CODE COULD BE MADE"),
                         (ValueError(CONTACTS[0][1]), "NO CODE COULD BE MADE")):
            b = Badge(qr=qr)
            b.press(UP)
            self.assertEqual(b.shown[0], "EMAIL")
            self.assertIn(text, b.shown)
            self.assertFalse([o for o in b.shown if isinstance(o, tuple) or "pixel" in o])

    def test_missing_encoder(self):
        b = Badge(without=("cqr",))
        b.press(UP)
        self.assertEqual(b.shown[0], "EMAIL")
        self.assertIn("NO CODE COULD BE MADE", b.shown)

    def test_timeout_starts_once_the_code_is_up(self):
        b = Badge(qr_ms=5000)
        b.press(UP)
        b.run(29000)
        self.assertEqual(b.screen()[0], "code")
        b.press(UP)
        b.run(29000)
        self.assertEqual(b.screen()[0], "code")
        b.run(1000)
        self.assertEqual(b.screen()[0], "card")


class Hide(unittest.TestCase):
    ROUTES = {"name": (), "contact": (UP,), "picker": (B,), "escape": (B, B), "runner": (B, DOWN, B),
              "circuit": (B, UP, B)}

    def check_quiet(self, b):
        self.assertEqual(b.shown, [HIDDEN])
        self.assertEqual(b.timers, {})
        frames = b.frames
        b.press(A, B, UP, DOWN, A | B, UP | DOWN)
        b.run(600000)
        self.assertEqual((b.shown, b.frames), ([HIDDEN], frames))
        b.press(C)
        self.assertEqual(b.screen(), ("card", "ONE"))

    def test_from_every_screen(self):
        for mask in (C, C | A, C | B | UP, C | DOWN):
            for route in self.ROUTES.values():
                b = Badge()
                b.press(*route)
                b.press(mask)
                self.check_quiet(b)
                self.assertIsNone(b.main.APP.game)

    def test_from_a_result(self):
        b = Badge()
        b.press(B, B)
        Game.outcome = (True, ("A",))
        b.press(A)
        b.press(C)
        self.check_quiet(b)

    def test_shown_even_after_a_display_timeout(self):
        b = Badge()
        b.press(UP)
        b.timeouts = 2
        b.press(C)
        self.assertEqual(b.screen()[0], "code")
        b.run(200)
        self.check_quiet(b)


class Input(unittest.TestCase):
    def test_other_combinations_do_nothing(self):
        for route in Hide.ROUTES.values():
            b = Badge(motion=False)
            b.press(*route)
            shown = b.shown
            for mask in (0, A | B, A | UP, B | DOWN, UP | DOWN, A | B | UP | DOWN):
                b.press(mask)
            self.assertEqual(b.shown, shown)
            for game in Game.made:
                self.assertFalse([e for e in game.log if e[0] == "press"])


class Picker(unittest.TestCase):
    def test_wraps_both_ways_and_opens_on_the_first(self):
        b = Badge()
        titles = []
        for mask in (B, DOWN, DOWN, DOWN, DOWN, UP, UP, UP, UP):
            b.press(mask)
            titles.append(b.shown[2])
        self.assertEqual(titles, ["ESCAPE", "PACKET", "CIRCUIT", "CAPTURE", "ESCAPE",
                                  "CAPTURE", "CIRCUIT", "PACKET", "ESCAPE"])
        for label in ("A BACK", "B PLAY", "C HIDE"):
            self.assertIn(label, b.shown)
        b.press(DOWN, A)
        self.assertEqual(b.screen()[0], "card")
        b.press(B)
        self.assertEqual(b.shown[2], "ESCAPE")

    def test_games_load_only_when_started(self):
        b = Badge(without=("runner",))
        b.press(B, DOWN, B)
        self.assertEqual((b.screen(), Game.made), (PICKER, []))
        self.assertIn("THIS GAME IS NOT INSTALLED", b.shown)
        b.press(DOWN)
        self.assertNotIn("THIS GAME IS NOT INSTALLED", b.shown)
        b.press(B)
        self.assertEqual(b.screen(), ("game", "circuit"))

    def test_timeout(self):
        b = Badge()
        b.press(B)
        b.run(29999)
        self.assertEqual(b.screen(), PICKER)
        b.run(1)
        self.assertEqual(b.screen()[0], "card")


class Play(unittest.TestCase):
    def test_buttons_reach_the_game_but_the_start_does_not(self):
        for down, name in enumerate(("escape", "runner", "circuit")):
            b = Badge()
            b.press(B, *[DOWN] * down)
            b.press(B)
            game, = Game.made
            self.assertEqual((game.name, game.level, game.log), (name, 1, []))
            b.press(A, B, UP, DOWN)
            self.assertEqual([m for e, m in game.log if e == "press"], [A, B, UP, DOWN])
            self.assertEqual(b.screen(), ("game", name))

    def test_turn_games_wait(self):
        b = Badge()
        b.press(B, B)
        frames = b.frames
        b.run(89999)
        self.assertEqual((b.frames, b.screen()), (frames, ("game", "escape")))
        b.press(UP)
        b.run(89999)
        self.assertEqual(b.screen(), ("game", "escape"))
        b.run(1)
        self.assertEqual(b.screen()[0], "card")
        self.assertIsNone(b.main.APP.game)

    def test_runner_gets_all_the_time_that_passed(self):
        b = Badge()
        b.press(B, DOWN, B)
        game, = Game.made
        t0 = b.now
        b.run(390)  # crosses nothing but timer steps
        b.busy = True
        frames = b.frames
        b.run(400)
        self.assertEqual(b.frames, frames)
        b.now += 7
        b.press(UP)
        self.assertEqual(game.log[-1], ("press", UP))
        self.assertEqual(sum(ms for e, ms in game.log if e == "advance"), b.now - t0)

    def test_runner_idles_out(self):
        b = Badge()
        b.press(B, DOWN, B)
        b.run(89900)
        self.assertEqual(b.screen(), ("game", "runner"))
        b.run(200)
        self.assertEqual(b.screen()[0], "card")

    def test_runner_ends_on_a_timer(self):
        b = Badge()
        b.press(B, DOWN, B)
        Game.outcome = (False, ("DISTANCE 12",))
        b.run(40)
        self.assertIn("RUN OVER", b.shown)
        log = list(Game.made[0].log)
        b.run(1000)
        self.assertEqual(Game.made[0].log, log)

    def crash(self):
        """The runner ends while its last frame is still being sent."""
        b = Badge()
        b.press(B, DOWN, B)
        b.run(80)
        b.busy = True
        b.waits = 0
        Game.outcome = (False, ("DISTANCE 12",))
        b.run(40)
        self.assertEqual(b.main.APP.screen, b.main.RESULT)
        self.assertIsNone(b.main.APP.game)
        self.assertEqual(b.screen(), ("game", "runner"))
        return b

    def test_result_waits_for_a_busy_panel_without_blocking(self):
        b = self.crash()
        frames = b.frames
        b.run(300)
        self.assertEqual((b.waits, b.frames), (0, frames))
        b.busy = False
        b.run(10)
        self.assertIn("RUN OVER", b.shown)
        self.assertEqual((b.waits, b.frames), (0, frames + 1))
        b.run(29000)
        self.assertEqual(b.frames, frames + 1)
        b.run(1000)
        self.assertEqual(b.screen()[0], "card")

    def test_hide_replaces_a_result_that_was_never_drawn(self):
        b = self.crash()
        (handle, (_, callback, _)), = b.timers.items()
        b.press(C)
        self.assertEqual((b.main.APP.screen, b.waits), (b.main.BREAK, 0))
        callback((0, 1), handle)  # the redraw meant for the result
        frames = b.frames
        b.busy = False
        b.run(10)
        self.assertEqual((b.shown, b.frames, b.timers, b.waits), ([HIDDEN], frames + 1, {}, 0))

    def test_no_screen_waits_for_the_panel(self):
        for route in ((A,), (UP,), (B,), (B, B), (C,)):
            b = Badge()
            b.busy, b.waits = True, 0
            b.press(*route)
            b.run(50)
            self.assertEqual((b.waits, b.frames), (0, 1))
            b.busy = False
            b.run(10)
            self.assertEqual(b.frames, 2)

    def test_callback_of_an_earlier_round(self):
        b = Badge()
        b.press(B, DOWN, B)
        (handle, (_, callback, _)), = b.timers.items()
        b.press(C, C, B, DOWN, B)
        self.assertEqual(len(Game.made), 2)
        b.now += 40
        callback((0, 1), handle)
        self.assertEqual([g.log for g in Game.made], [[], []])


class Result(unittest.TestCase):
    def finish(self, won, b=None):
        b = b or Badge()
        if not Game.made:
            b.press(B, B)
        Game.outcome = (won, ("ONE", "X" * 25, "THREE"))
        b.press(UP)
        return b

    def test_win_goes_to_the_next_level(self):
        b = self.finish(True)
        for text in ("LEVEL CLEAR", "LEVEL 1", "X" * 25, "THREE", "A GAMES", "B NEXT"):
            self.assertIn(text, b.shown)
        b.press(B)
        self.assertEqual([g.level for g in Game.made], [1, 2])
        self.assertEqual(Game.made[1].log, [])
        self.finish(True, b)
        self.assertIn("LEVEL 2", b.shown)

    def test_loss_replays_the_same_map(self):
        b = self.finish(False)
        self.assertIn("B REPLAY", b.shown)
        b.run(500)
        b.press(B)
        first, second = Game.made
        self.assertEqual((first.level, first.seed), (second.level, second.seed))

    def test_up_down_ignored_and_a_returns_to_the_picker(self):
        b = self.finish(False)
        shown = b.shown
        b.run(20000)
        b.press(UP, DOWN)
        self.assertEqual(b.shown, shown)
        b.run(10000)
        self.assertEqual(b.screen()[0], "card")
        b = self.finish(True, Badge())
        b.press(A)
        self.assertEqual(b.screen(), PICKER)


class Resume(unittest.TestCase):
    def test_returns_to_the_name(self):
        for route in Hide.ROUTES.values():
            b = Badge()
            b.press(*route)
            b.main.on_event((0, 1), RESUMED, 0)
            self.assertEqual(b.screen()[0], "card")
            self.assertIsNone(b.main.APP.game)

    def test_stays_on_a_break(self):
        b = Badge()
        b.press(C)
        frames = b.frames
        b.main.on_event((0, 1), RESUMED, 0)
        self.assertEqual((b.shown, b.frames, b.timers), ([HIDDEN], frames + 1, {}))

    def test_events_from_before_a_hold_do_nothing(self):
        stale = [(C, UP), (UP,), (C,), (C, B, B), ("timer", UP, "timer"), (UP, C, C, DOWN, A, B)]
        for name, route in list(Hide.ROUTES.items()) + [("break", (C,))]:
            for events in stale:
                b = Badge()
                b.press(*route)
                if "timer" in events and not b.timers:
                    continue
                if b.main.APP.period == 0 and events.count("timer") > 1:
                    events = events[:2]
                games, frames = [list(g.log) for g in Game.made], b.frames
                b.now += 600000
                b.deliver(*events + (RESUMED,))
                self.assertEqual(b.frames, frames + 1, (name, events))
                self.assertEqual(b.shown, [HIDDEN] if name == "break" else [("card", "PIXEL", "ONE", b.shown[0][-1])])
                self.assertEqual([g.log for g in Game.made], games)

    def test_presses_after_the_resume_count(self):
        b = Badge()
        b.press(C)
        b.deliver(UP, RESUMED, C, UP)
        self.assertEqual(b.screen(), ("code", CONTACTS[0][1]))

    def test_a_full_queue_may_have_lost_the_resume(self):
        name = ("card", "ONE")
        for events, on_break, outside in (
                ((C, UP) * 4, HIDDEN, HIDDEN), ((UP,) * 7 + (C,), HIDDEN, HIDDEN), ((C,) + (UP,) * 7, HIDDEN, HIDDEN),
                ((UP | C,) + (UP,) * 7, HIDDEN, HIDDEN), ((UP, B) * 4, HIDDEN, name),
                # The resume did arrive: C came before the hold, then after it.
                ((C,) * 7 + (RESUMED,), HIDDEN, name), ((UP,) * 6 + (RESUMED, C), HIDDEN, HIDDEN)):
            for route, shown in (((C,), on_break), ((), outside), ((UP,), outside), ((B, DOWN, B), outside)):
                b = Badge()
                b.press(*route)
                frames = b.frames
                b.deliver(*events)
                self.assertEqual((b.screen(), b.frames), (shown, frames + 1), (route, events))
                self.assertIsNone(b.main.APP.game)
                b.press(C)  # input works again
                self.assertEqual(b.screen(), name if shown == HIDDEN else HIDDEN)

    def test_queued_presses_without_a_hold_all_count_and_draw_once(self):
        b = Badge()
        frames = b.frames
        b.deliver(UP, DOWN, DOWN)
        self.assertEqual((b.screen(), b.frames), (("code", CONTACTS[2][1]), frames + 1))
        b.deliver(A, UP, C)
        self.assertEqual((b.shown, b.frames, b.timers), ([HIDDEN], frames + 2, {}))

    def test_other_events_do_not_strand_a_press(self):
        b = Badge(motion=False)
        b.queue = 1
        b.press(UP)
        self.assertEqual(b.screen()[0], "card")
        b.queue = 0
        b.main.on_event((0, 1), 0x4210, 0)
        self.assertEqual(b.screen()[0], "code")


class Setup(unittest.TestCase):
    def test_prompt_without_codes(self):
        for options, reason in (({"raw": OSError(2)}, "NO SETTINGS.JSON FOUND"),
                                ({"raw": b"{"}, "SETTINGS.JSON NOT VALID"),
                                ({"raw": b"{}"}, "NAME IS MISSING"),
                                ({"fits": False}, "USE A SHORTER NAME")):
            b = Badge(**options)
            self.assertEqual(b.shown[:2], ["BADGE SETUP", reason])
            shown = b.shown
            b.press(A, B, C, UP, DOWN, A | C)
            b.run(600000)
            b.main.on_event((0, 1), RESUMED, 0)
            self.assertEqual((b.shown, b.timers), (shown, {}))

    def test_a_new_launch_reads_the_file_again(self):
        self.assertEqual(Badge(contacts=7).main.APP.cfg.name, "PIXEL")
        self.assertIsNone(Badge(raw=b"").main.APP.cfg)
        b = Badge(raw=b'{"name": "OTHER"}')
        self.assertEqual(b.shown, [("card", "OTHER", None, 0)])


class Cycle(unittest.TestCase):
    def test_no_timers_or_games_pile_up(self):
        b = Badge()
        for _ in range(50):
            for down in range(3):
                b.press(B, *[DOWN] * down)
                b.press(B, UP)
                b.run(200)
                b.press(C, C, UP, DOWN, A)
        self.assertEqual(len(b.timers), 1)
        self.assertIsNone(b.main.APP.game)


if __name__ == "__main__":
    unittest.main()
