# CTF in Citizen (CTF09)

The [Citizen app](citizen-app.md) is where players see the [Model Citizens CTF](ctf.md). [`apps/citizen/ctf.py`](../apps/citizen/ctf.py) is the fourth entry of its Games menu. It asks the [worker](ctf-worker.md) of the package `ctf` for everything, and it never starts, stops or administers the game.

Nothing here has run on a badge. [What still needs a badge](#what-still-needs-a-badge) lists the open checks.

## For the wearer

1. Install both apps, and start the CTF worker in the launcher with B on CTF Controls. The game itself is started in CTF Controls.
2. In Citizen press B for Games, UP for the last entry and B to open it.
3. Hand over the badge. Each player takes one of three pseudonyms or writes a name. The screen before it says that name and points are public. There is no password: who types a name gets its points.

| Screen | Up / Down | A | B |
| --- | --- | --- | --- |
| Lists | Choose | Back | Open |
| Name | Choose a row | Next character in the row | Take it |
| Cards, hint and lesson | Page | Back | Answer, on the cards only |
| Questions | Choose | Previous question | Take it, then the next |
| Code from the phone | `U` / `D` | `A` | `B` |
| Last look at an answer | Leave it | Change it | Send |
| QR code | Code or text | Back | Enter the phone's code, for a round |
| Leaderboard | Page | Menu | |

C hides everything at once and leaves the game running. While the code from the phone is entered, only C and HOME lead out before the sixth button. HOME and the return to Citizen lead to the name card. Players then find their session in the menu under their name.

The header shows whose turn it is. Two players take turns through the menu, and each has their own puzzles.

After an answer the badge says one of these:

| Screen | Meaning |
| --- | --- |
| `SOLVED`, `SOLVED BEFORE` | The flag and the total. B explains the round. |
| `NOT RIGHT` | No points. Three of these are followed by a wait of 30 seconds. |
| `PLEASE WAIT` | The answer was not checked. The seconds count down, then B sends the same answer. |
| `NO POINTS YET` | The answer is right but not saved. B sends it again. If the score list is full, tell the wearer. |
| `NO REPLY YET`, `STILL SAVING` | Nobody knows yet. Send it again: a round counts only once. |

The invitation is a QR code with the address of the phone page. It exists only in phone mode, during a game and while new players are allowed.

If no worker runs, no game is on or the settings are not valid, the entry says so and the rest of Citizen works.

### Privacy

- The address in a QR code holds the site, the round and its seed, never a nickname.
- Names and points are on the leaderboard, which anybody with the badge in hand can open.
- When the worker ends or restarts, the app forgets session, seed, code and invitation. It does the same when the view is left, and that includes C and HOME.

## For the next author

### Another entry of the menu

An entry of `GAMES` in `main.py` whose last field is `None` is a view and not a game. `load_game()` returns its class. The inbox (CTF10) can be another one. `main.py` keeps the buttons, the timer and `present()`, and uses this of a view:

| Member | Use |
| --- | --- |
| `View(time, reply)` | `reply` is the callback for its IPC requests. |
| `open()`, `press(mask)`, `tick()`, `answer()` | The first step, a button, the time in `due`, a reply that `hold()` has kept |
| `hold(rid, status, value)` | Keeps a reply and does nothing else |
| `draw(board)` | Draws the whole screen. It can be called again for the same screen. |
| `fail()` | Memory ran out in one of the calls above. It must need none itself. |
| `close()` | Something else is shown now. Drop all data and the request. |
| `left`, `fresh` | Set by the view: go back to the menu, draw again |
| `due`, `IDLE_MS` | When it wants `tick()`, or `None`, and its idle time |

C, HOME and the full-queue rule are the same as for games and never reach the view.

### One timer

`main.py` sets its one timer to the earlier of `due` and the idle time. A view has one `due`, because it does one thing at a time: show that a request takes long, repeat it after `busy`, look for changes, or count a second.

The idle time is 180 seconds, not 30, because reading cards, typing a name and solving on a phone take minutes without a press. Every button starts it again. Replies and looks for changes do not.

### Requests

- `lookup("ctf")` and `hello` come first, every time the view is opened. All requests go to that token. `MISSING` or `PEER_GONE` clears everything.
- One request is outstanding. An answer has a timeout of 15 seconds, everything else 4.
- After `busy` the same request goes out again each second, five times. Then the player decides.
- A button, C or a new request cancels the old one. A reply counts only if its number is the current one.
- The leaderboard asks `hello` every 5 seconds and reads its page again if `rev` has changed. A QR code asks `invite` or `round` every 5 seconds. Both happen only while they are shown, and nothing is drawn without a change. No other screen asks by itself, except up to five times while the worker is not ready.

### Lack of memory

Any callback can fail. If the view fails, it shows `NO MEMORY`. If a drawing fails, the old screen stays and the app tries again after 100 ms. If `main.py` itself fails, the button may be lost. The app then does what it does after a full queue: it shows the name card, or the break if the button was C.

One case remains, as for every client in V1: a reply is decoded before the app is called.

## Tests

```sh
nix build -L .#checks.x86_64-linux.citizen-ctf-tests
```

[`test_ctf.py`](../tests/citizen/test_ctf.py) runs Citizen under the real shell with the real worker and store on the fake flash. Two players solve every round with buttons in both modes. Each presented frame must fit the panel. [`ctf_frames.py`](../tests/citizen/ctf_frames.py) reads every QR code with ZXing-C++ and ZBar. `--pictures DIR` writes the fullest frame of each kind of screen as a PNG:

```sh
python3 tests/citizen/ctf_frames.py <log of test_ctf.py> --pictures <folder outside the repository>
```

[`test_ctf_mutants.py`](../tests/citizen/test_ctf_mutants.py) plants one defect at a time and requires the test to fail for its reason.

The host has a virtual clock, takes turns between the cores and never runs out of memory by itself. The memory case raises the error at chosen places.

## What still needs a badge

- The time to load `ctf.py` and to draw each screen, and how late C and HOME act meanwhile.
- `hello` and a right answer with real flash, with the worker on the other core.
- The free heap with a full season and two sessions.
- Every kind of QR code scanned with Android and iOS, at the longest address.
- Whether first-time players can write a name, enter a code and read the cards, and whether 180 seconds are right.
- HOME, sleep, a dimmed display and USB disk mode during a round.
