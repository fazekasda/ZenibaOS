# SPDX-License-Identifier: Apache-2.0
#
# Model Citizens, the 40C3 badge (docs/citizen-app.md). This module owns the
# screens, the buttons, the one timer and every present(). It draws the
# contact, picker, result and setup screens. The rest is imported when first
# needed: cart (name card and break), cqr (QR codes), the games escape,
# runner and circuit, ctf, the players' view of the CTF, and inbox, the
# wearer's messages.
#
# The CTF is a view and not a game: it has several screens, asks a worker and
# waits for the replies. main.py passes it buttons, ticks and replies, asks it
# to draw and closes it when anything else is shown. The inbox is a view too.
# It exists only in an image that gives Citizen the mailbox, zeniba_mailbox,
# which also tells the name card how many messages are unread.
#
# If memory runs out in a callback, the app drops what it was doing and shows
# the name card, or the break if C was pressed.
#
# One timer exists at a time, and none on a screen that waits for nothing, so
# a break runs no code until a button is pressed.
#
# Nothing happens inside the callback of one event while more are queued.
# After a Home hold the events queued before it come first and EV_RESUMED
# last, and they must not act on the badge the wearer has come back to. So
# each callback only notes its event, and the one that finds the queue empty
# handles what is noted. Because timers change only then, no event of a
# cancelled timer is ever queued, and every queued event reaches this module.
import time

import _zeniba as z
import _zeniba_board as b

import settings

EV_BUTTONS = 0x4201
EV_RESUMED = 0x4202
EV_STORE = 0x4230  # a frozen service has put its object here
EV_MAIL = 0x4231  # the number of unread messages has changed
A, B, C, UP, DOWN = 0x10, 0x08, 0x04, 0x02, 0x01

# RGB565 of #031202, #DFEED5, #75B54B and #FAB93E.
DARK, LIGHT, GREEN, AMBER = 0x0080, 0xDF7A, 0x75A9, 0xFDC7

SETUP, NAME, CONTACT, PICKER, PLAY, RESULT, BREAK, VIEW = range(8)

FRAME_MS = 125  # the name card, 8 updates a second
FRAMES = 40  # one cycle of its artwork, five seconds
LIVE_MS = 40  # a game that runs by itself
SHORT_MS = 100  # until the next try after memory ran out
RETRY_MS = 10  # until the panel can take a new screen; a frame needs about 8
IDLE_MS = 30000  # contacts, the picker and results
HINT_MS = 5000  # the hint on the name card, when no contact is valid
PLAY_IDLE_MS = 90000
# The queue holds eight events. The shell posts EV_RESUMED once and does not
# see that a full queue refused it. The first event out of a full queue
# leaves this many behind.
FULL = 7
# Noted among the button masks: the timer fired, a request ended.
TICK, REPLY = 0, 0x100
OPEN = 0x200  # the first step of a view
MAIL = 0x400  # EV_MAIL
DONE = 0x800  # the call that a view left pending has ended

# The columns beside a QR code hold six characters.
SIDE = {"Discord": ("DIS-", "CORD"), "Telegram": ("TELE-", "GRAM"), "Instagram": ("INSTA-", "GRAM")}

# Title, goal and controls, two lines each, then whether time moves the game,
# or None for a view.
GAMES = (
    ("ESCAPE", "THE MODEL", "COLLECT THE ID FRAGMENTS", "AND REACH THE CITY EXIT",
     "UP/DOWN: MOVE", "A: LEFT  B: RIGHT", False),
    ("PACKET", "RUNNER", "DODGE THE FIREWALLS", "AND COLLECT BANDWIDTH",
     "UP/DOWN: CHANGE LANE", "A: SHIELD  B: BOOST", True),
    ("CIRCUIT", "BREAKER", "POWER EVERY CITIZEN", "BEFORE MOVES RUN OUT",
     "UP/DOWN: CHANGE ROW", "A: COLUMN  B: ROTATE", False),
    ("CAPTURE", "THE FLAG", "FIND THE MISSING PARCEL IN", "THREE NETWORK PUZZLES",
     "UP/DOWN: CHOOSE", "A: BACK  B: GO ON", None),
)
# Listed after the games if the mailbox is there.
INBOX = ("CITIZEN", "INBOX", "MESSAGES THAT VISITORS", "LEFT FOR YOU", "OPENS WITH YOUR PIN",
         "UP, DOWN, A AND B", None)


def load_game(i):
    if i == 0:
        import escape as m
    elif i == 1:
        import runner as m
    elif i == 2:
        import circuit as m
    elif i == 3:
        import ctf as m
        return m.View
    else:
        import inbox as m
        return m.View
    return m.Game


def no_memory(e):
    """Whether e says that memory ran out. MicroPython then leaves out the
    arguments of whatever exception it had to raise."""
    return isinstance(e, MemoryError) or not e.args


def footer(a, bb, c):
    # Each label sits above its button: left, middle and right.
    b.text(4, 108, a, 1, LIGHT)
    b.text(80 - len(bb) * 3, 108, bb, 1, LIGHT)
    b.text(157 - len(c) * 6, 108, c, 1, LIGHT)


def clear():
    b.fill(0, 0, b.WIDTH, b.HEIGHT, DARK)


class App:
    def __init__(self):
        self.timer = None
        self.period = 0  # of the timer, 0 for one that fires once
        self.deadline = None  # when an idle screen gives way to the name
        self.dirty = False  # the panel does not show the current screen yet
        self.fresh = False  # a button or the timer changed what to show
        self.moving = False  # the timer moved the artwork or the game
        self.noted = []  # button masks and TICKs waiting for an empty queue
        self.back = False  # the app was resumed
        self.flood = False  # EV_RESUMED may be lost: drop what is queued
        self.hide = False  # but C was among it
        self.screen = SETUP
        self.topic = 0
        self.contact_hint = False
        self.frame = 0
        self.contact = 0
        self.pick = 0
        self.missing = ""  # why the picked game could not be loaded
        self.retry = RETRY_MS
        self.view = None
        self.box = None  # the mailbox
        self.store = False  # EV_STORE came and it is not looked for yet
        self.unread = 0  # on the name card
        self.looked = False  # that number is read since the card came
        self.drop_game()
        self.cfg, self.reason = settings.load(z.read)
        if self.cfg is not None:
            import cart

            self.cart = cart
            if cart.fits(self.cfg.name):
                self.screen = NAME
            else:
                self.cfg, self.reason = None, "USE A SHORTER NAME"
        self.show(self.screen)
        self.settle()

    def drop_game(self):
        self.game = None
        self.live = False
        self.result = None
        self.moved = 0  # when a live game was last advanced

    # ---- the timer ----

    def cancel(self):
        if self.timer is not None:
            z.cancel(self.timer)
            self.timer = None

    def arm(self):
        """Sets the timer the current screen needs, if any."""
        period, ms = 0, None
        if self.live:
            period = LIVE_MS
        elif self.dirty:
            ms = self.retry
        elif self.screen == NAME and self.cfg.motion:
            period = FRAME_MS
        elif self.deadline is not None:
            now = time.ticks_ms()
            ms = time.ticks_diff(self.deadline, now)
            if self.screen == VIEW and self.view.due is not None:
                ms = min(ms, time.ticks_diff(self.view.due, now))
            ms = max(1, ms)
        if period and self.timer is not None and self.period == period:
            return  # it already repeats at this rate
        self.cancel()
        self.period = period
        if period:
            self.timer = z.after(period, tick, period)
        elif ms is not None:
            self.timer = z.after(ms, tick)

    def touch(self):
        """Starts the inactivity time of the current screen again."""
        s = self.screen
        ms = PLAY_IDLE_MS if s == PLAY else self.view.IDLE_MS if s == VIEW else HINT_MS if s == NAME else IDLE_MS
        idle = s in (CONTACT, PICKER, PLAY, RESULT, VIEW) or s == NAME and self.contact_hint
        self.deadline = time.ticks_add(time.ticks_ms(), ms) if idle else None

    # ---- events ----

    def note(self, item):
        self.noted.append(item)
        self.drain()

    def tick(self, handle):
        if handle == self.timer:
            if not self.period:
                self.timer = None
            self.note(TICK)
        else:
            self.drain()

    def resumed(self):
        self.noted = []
        self.hide = False  # that C was pressed before the hold
        self.back = True
        self.drain()

    def replied(self, rid, status, value):
        if self.view:
            self.view.hold(rid, status, value)
        self.note(REPLY)

    def short(self, mask):
        """Memory ran out in a callback, so a press may be lost and a timer
        missing. The next drain() that has memory treats this as a full
        queue. Nothing here needs any, but a new timer can."""
        if mask & C:
            self.hide = True
        self.flood = True
        self.back = True
        if (self.timer is None or not self.period) and not z.queued(0):
            self.cancel()
            self.period = 0
            try:
                self.timer = z.after(SHORT_MS, tick)
            except Exception:  # then the next press goes on
                pass

    def drain(self):
        left = z.queued(0)
        if left >= FULL:
            self.flood = self.back = True
        if self.flood:
            # Whether these came before a hold or after it is unknown. Drop
            # them, but a wearer who pressed C gets the break either way.
            self.hide = self.hide or any(item & C for item in self.noted)
            self.noted = []
        if left:
            return
        if self.store:
            self.find_box()
        if self.back:
            if self.screen not in (SETUP, BREAK):
                self.show(BREAK if self.hide else NAME)
            self.back = self.flood = self.hide = False
            self.fresh = True
        # If memory runs out below, the next drain() still knows of a C.
        for item in self.noted:
            if item & C:
                self.hide = True
        noted, self.noted = self.noted, []
        for item in noted:
            if item == TICK:
                self.step()
            elif item == MAIL:
                self.looked = False
                if self.screen == VIEW:
                    self.feed(MAIL)
            elif item != REPLY:
                self.press(item)
            elif self.screen == VIEW:
                self.feed(REPLY)
        self.hide = False
        self.settle()

    def step(self):
        """The timer fired."""
        if self.fresh:  # a button came first and starts the time again
            return
        now = time.ticks_ms()
        if self.live and self.advance(now):
            return
        if self.deadline is not None and time.ticks_diff(self.deadline, now) <= 0:
            self.show(NAME)
            return
        if self.screen == VIEW:
            self.feed(TICK)
            return
        self.moving = self.live
        if self.screen == NAME and self.cfg.motion and not self.dirty:
            self.frame = (self.frame + 1) % FRAMES
            self.moving = True

    # ---- the mailbox ----

    def find_box(self):
        """The mailbox is in the module cache once EV_STORE has come. An
        image without it sends the event for other services."""
        try:
            import zeniba_mailbox

            self.box = zeniba_mailbox
            self.looked = False
            self.fresh = self.fresh or self.screen == PICKER
        except ImportError:
            pass
        self.store = False

    def look(self):
        """Reads the number of unread messages for the card and asks to hear
        when it changes. A number that cannot be read is not asked about."""
        self.looked = True
        try:
            n = self.box.unread()
            self.box.watch(n)
        except Exception as e:  # noqa: BLE001
            if not (isinstance(e, OSError) or no_memory(e)):
                raise
            n = 0
        if n != self.unread:
            self.unread = n
            self.fresh = True

    def games(self):
        """The entries of the Games menu."""
        return GAMES + (INBOX,) if self.box else GAMES

    def settle(self):
        """Draws once for all that was handled, then sets the timer."""
        if self.screen == NAME and self.box and not self.looked:
            self.look()
        # While the last frame is on its way to the panel, drawing would wait
        # for it and hold up the buttons. A new screen is then drawn by the
        # retry timer, as whatever the screen is by that time. A moving frame
        # is left out.
        new = self.fresh or self.dirty
        if (new or self.moving) and b.ready():
            self.paint()
        elif self.fresh:
            self.dirty = True
        if self.fresh or new and not self.dirty:
            # The inactivity time starts once the screen is up: a QR code can
            # take a while to make. A view also draws without a press, so there
            # only a press starts it.
            if self.screen != VIEW:
                self.touch()
        self.fresh = self.moving = False
        self.arm()

    # ---- drawing ----

    def show(self, screen):
        if screen != VIEW and self.view:
            self.view.close()
            self.view = None
        self.screen = screen
        self.contact_hint = False
        if screen not in (PLAY, RESULT):
            self.drop_game()
        self.looked = False
        if self.box and screen != NAME:
            self.box.unwatch()
        self.fresh = True

    def paint(self):
        self.retry = RETRY_MS
        try:
            self.draw()
            self.dirty = b.present() != 0
            if self.screen == VIEW:
                self.view.seen = not self.dirty
        except OSError:  # the panel did not finish the frame before this one
            self.dirty = True
        except Exception as e:  # noqa: BLE001
            if not no_memory(e):
                raise
            self.retry = SHORT_MS
            self.dirty = True

    def draw(self):
        s = self.screen
        if s == NAME:
            topics = self.cfg.topics
            topic = topics[self.topic] if topics else None
            key = "A TOPIC"
            if self.contact_hint:  # two lines of the card, like a long topic
                topic, key = "ENABLE A VALID CONTACT IN SETTINGS.JSON", "A BACK"
            self.cart.card(b, self.cfg.name, topic, self.frame, key)
            if self.unread:
                self.cart.envelope(b, self.unread)
        elif s == BREAK:
            clear()
            self.cart.quiet(b, self.cfg.name)
        elif s == PLAY:
            self.game.draw(b)
        elif s == CONTACT:
            self.draw_contact()
        elif s == PICKER:
            self.draw_picker()
        elif s == RESULT:
            self.draw_result()
        elif s == VIEW:
            self.view.draw(b)
        else:
            self.draw_setup()

    def draw_contact(self):
        service, payload = self.cfg.contacts[self.contact]
        where = "%d/%d" % (self.contact + 1, len(self.cfg.contacts))
        clear()
        problem = None
        try:
            import cqr

            if not cqr.draw(b, payload):
                problem = "LINK TOO LONG FOR A CODE"
        except OSError:
            raise  # the panel was busy: paint() tries again
        except Exception:  # whatever went wrong, never show half a code
            problem = "NO CODE COULD BE MADE"
        if problem:
            clear()
            b.text(4, 6, service.upper(), 2, LIGHT)
            b.text(4, 30, where, 1, LIGHT)
            b.text(4, 56, problem, 1, AMBER)
            footer("A BACK", "", "C HIDE")
            return
        y = 8
        for part in SIDE.get(service, (service.upper(),)):
            b.text(123, y, part, 1, AMBER)
            y += 10
        b.text(123, 34, where, 1, LIGHT)
        b.text(123, 88, "A BACK", 1, LIGHT)
        b.text(123, 108, "C HIDE", 1, LIGHT)

    def draw_picker(self):
        games = self.games()
        g = games[self.pick]
        clear()
        b.text(4, 4, "GAMES", 1, GREEN)
        b.text(139, 4, "%d/%d" % (self.pick + 1, len(games)), 1, LIGHT)
        b.text(4, 18, g[0], 2, AMBER)
        b.text(4, 35, g[1], 2, AMBER)
        if self.missing:
            b.text(4, 58, self.missing, 1, LIGHT)
        else:
            b.text(4, 56, g[2], 1, LIGHT)
            b.text(4, 65, g[3], 1, LIGHT)
            b.text(4, 80, g[4], 1, GREEN)
            b.text(4, 89, g[5], 1, GREEN)
        footer("A BACK", "B OPEN" if g is INBOX else "B PLAY", "C HIDE")

    def draw_result(self):
        won, lines = self.result
        clear()
        b.text(4, 6, "LEVEL CLEAR" if won else "RUN OVER", 2, GREEN if won else AMBER)
        b.text(4, 28, "LEVEL %d" % self.level, 1, LIGHT)
        y = 48
        for line in lines[:3]:
            b.text(4, y, line, 1, LIGHT)
            y += 14
        footer("A GAMES", "B NEXT" if won else "B REPLAY", "C HIDE")

    def draw_setup(self):
        clear()
        b.text(4, 6, "BADGE SETUP", 2, LIGHT)
        b.text(4, 34, self.reason, 1, AMBER)
        b.text(4, 56, "EDIT THIS FILE OVER USB:", 1, LIGHT)
        b.text(4, 68, "APPS/CITIZEN/", 1, LIGHT)
        b.text(4, 77, "SETTINGS.JSON", 1, LIGHT)
        b.text(4, 95, "THEN EJECT THE DRIVE", 1, LIGHT)

    # ---- games ----

    def begin(self, level, seed):
        """Starts the picked game. The press that got here is used up."""
        self.drop_game()
        try:
            game = load_game(self.pick)
        except Exception as e:  # noqa: BLE001
            if no_memory(e):
                self.missing = "NOT ENOUGH MEMORY JUST NOW"
            elif isinstance(e, (ImportError, OSError)):
                self.missing = "THIS GAME IS NOT INSTALLED"
            else:
                raise
            self.show(PICKER)
            return
        if self.games()[self.pick][-1] is None:
            self.view = game(time, replied)
            self.show(VIEW)
            self.touch()
            self.feed(OPEN)
            return
        self.level, self.seed = level, seed
        self.game = game(level, seed)
        self.live = GAMES[self.pick][-1]
        self.moved = time.ticks_ms()
        self.show(PLAY)

    def advance(self, now):
        """Moves a live game up to now. True if that ended it."""
        ms = time.ticks_diff(now, self.moved)
        self.moved = now
        if ms > 0:
            self.game.advance(ms)
        return self.ended()

    def feed(self, item, result=None):
        """Passes a button, TICK, REPLY, MAIL, OPEN or DONE with the result
        of the view's pending call to the view."""
        view = self.view
        try:
            if item == TICK:
                view.tick()
            elif item == REPLY:
                view.answer()
            elif item == OPEN:
                view.open()
            elif item == MAIL:
                view.mail()
            elif item == DONE:
                view.worked(result)
            else:
                view.press(item)
        except Exception as e:  # noqa: BLE001
            if not no_memory(e):
                raise
            view.fail()
        if view.left:
            self.show(PICKER)
        elif view.fresh:
            view.fresh = False
            self.fresh = True

    def worked(self, result):
        self.feed(DONE, result)
        self.settle()

    def ended(self):
        result = self.game.result()
        if result is None:
            return False
        self.drop_game()
        self.result = result
        self.show(RESULT)
        return True

    # ---- buttons ----

    def press(self, mask):
        s = self.screen
        if s == SETUP:
            return
        if s == VIEW and self.view.raw:  # a PIN is entered: C ends it
            self.touch()
            self.feed(mask)
            return
        if mask & C:  # wins over anything pressed with it
            self.show(NAME if s == BREAK else BREAK)
            return
        if s == BREAK or mask not in (A, B, UP, DOWN):
            return
        if s == NAME:
            self.press_name(mask)
        elif s == CONTACT:
            if mask in (A, B):
                self.show(NAME)
            else:
                self.contact = (self.contact + (1 if mask == DOWN else -1)) % len(self.cfg.contacts)
                self.show(CONTACT)
        elif s == PICKER:
            if mask == A:
                self.show(NAME)
            elif mask == B:
                self.begin(1, self.new_seed())
            else:
                self.missing = ""
                self.pick = (self.pick + (1 if mask == DOWN else -1)) % len(self.games())
                self.show(PICKER)
        elif s == PLAY:
            self.press_play(mask)
        elif s == VIEW:
            self.touch()  # also a press that changes nothing
            self.feed(mask)
        elif mask == A:
            self.missing = ""
            self.show(PICKER)
        elif mask == B:
            if self.result[0]:
                self.begin(self.level + 1, self.new_seed())
            else:
                self.begin(self.level, self.seed)  # the same map again

    def press_name(self, mask):
        if mask == A:
            if self.contact_hint:
                self.contact_hint = False
                self.fresh = True
            elif self.cfg.topics:
                self.topic = (self.topic + 1) % len(self.cfg.topics)
                self.fresh = True
        elif mask == B:
            self.pick = 0
            self.missing = ""
            self.show(PICKER)
        elif self.cfg.contacts:
            self.contact = 0 if mask == UP else 1 % len(self.cfg.contacts)
            self.show(CONTACT)
        else:
            self.contact_hint = True
            self.fresh = True

    def press_play(self, mask):
        # The lane before this press holds until now.
        if self.live and self.advance(time.ticks_ms()):
            return
        self.game.press(mask)
        if not self.ended():
            self.fresh = True

    def new_seed(self):
        return time.ticks_ms() & 0x3FFFFFFF


APP = None


def tick(ctx, handle):
    try:
        view = APP.view
        call = view and view.pending
        # As everything, the call waits until no event is queued, and a press
        # that hides the view or HOME drops it.
        if call and handle == APP.timer and not (APP.back or z.queued(0)):
            APP.timer = None
            view.pending = None
            try:
                # The call writes to flash on core 0, whose stack is short
                # (docs/ctf-flash.md). It is made here and no deeper.
                result = call[0](call[1])
            except Exception as e:  # noqa: BLE001
                if not (isinstance(e, OSError) or no_memory(e)):
                    raise
                result = e
            APP.worked(result)
        else:
            APP.tick(handle)
    except Exception as e:  # noqa: BLE001
        if not no_memory(e):
            raise
        APP.short(0)


def replied(ctx, rid, status, value):
    """The callback of a view's requests."""
    try:
        APP.replied(rid, status, value)
    except Exception as e:  # noqa: BLE001
        if not no_memory(e):
            raise
        APP.short(0)


def start(ctx):
    global APP
    APP = App()


def on_event(ctx, kind, arg):
    try:
        if kind == EV_BUTTONS and arg:
            APP.note(arg)
        elif kind == EV_RESUMED:
            APP.resumed()
        elif kind == EV_MAIL:
            APP.note(MAIL)
        else:
            if kind == EV_STORE:
                APP.store = True
            APP.drain()
    except Exception as e:  # noqa: BLE001
        if not no_memory(e):
            raise
        APP.short(arg if kind == EV_BUTTONS else 0)
