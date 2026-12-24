# CTF in Citizen (CTF09, CTF10)

The [Citizen app](citizen-app.md) is where players see the [Model Citizens CTF](ctf.md). [`apps/citizen/ctf.py`](../apps/citizen/ctf.py) is the fourth entry of its Games menu. It asks the [worker](ctf-worker.md) of the package `ctf` for everything, and it never starts, stops or administers the game. The fifth entry is the wearer's [inbox](#the-inbox).

| Mode | What Citizen shows |
| --- | --- |
| Offline | Two players take turns on the badge: nicknames, rounds, leaderboard |
| Phone | The same, plus the invitation. A round can also be solved on a [phone](#phone-games). |
| Hotspot | The leaderboard and the invitation. Players join and play in the browsers of their phones. The key of the badge's Wi-Fi is in CTF Controls and not here. If the game has a [live round](ctf-live-rounds.md), **Expert rounds** says that it is played on a laptop, with the address of the page. Without the hotspot the entry says why, and the next menu is without it. |

Nothing here has run on a badge. [What still needs a badge](#what-still-needs-a-badge) lists the open checks.

## For the wearer

1. Install both apps, and start the CTF worker in the launcher with B on CTF Controls. The game itself is started in CTF Controls.
2. In Citizen press B for Games, DOWN until **Capture the flag** shows and B to open it.
3. In an offline or phone game hand over the badge. Each player takes one of three pseudonyms or writes a name. The screen before it says that name and points are public. There is no password: who types a name gets its points.

| Screen | Up / Down | A | B |
| --- | --- | --- | --- |
| Lists | Choose | Back | Open |
| Name | Choose a row | Next character in the row | Take it |
| Cards, hint and lesson | Page | Back | Answer, on the cards only |
| Questions | Choose | Previous question | Take it, then the next |
| Last look at an answer | Leave it | Change it | Send |
| Invitation | Code or text | Menu | |
| Address of a round (phone game) | The badge's cards | Rounds | Answer view |
| Answer view (phone game) | A button of the code | A button of the code | A button of the code |
| Entered code (phone game) | Leave it | Enter again | Send |
| Leaderboard | Page | Menu | |

C hides everything at once and leaves the game running. HOME and the return to Citizen lead to the name card. Players then find their session in the menu under their name.

The header shows whose turn it is. Two players take turns through the menu, and each has their own puzzles.

After an answer the badge says one of these:

| Screen | Meaning |
| --- | --- |
| `SOLVED`, `SOLVED BEFORE` | The flag and the total. B explains the round. |
| `NOT RIGHT` | No points. Three of these are followed by a wait of 30 seconds. |
| `PLEASE WAIT` | The answer was not checked. The seconds count down, then B sends the same answer. |
| `NO POINTS YET` | The answer is right but not saved. B sends it again. If the score list is full, tell the wearer. |
| `NO REPLY YET`, `STILL SAVING` | Nobody knows yet. Send it again: a round counts only once. |

The invitation is a QR code with the address of the game and the same address as text. It exists only during a game and while new players are allowed, and goes away within 5 seconds after that ends. Offline there is none.

### Phone games

The phone page is a [static site](ctf-page.md), and the points are earned on the badge.

1. The player opens a round. The badge shows its address, `site` with the round and its seed after `#`, as a QR code. The player scans it.
2. The player solves the puzzle on the phone, which then shows six button presses.
3. On the badge the player presses B on the QR code (or takes **Code from the phone** on the round's list) and presses the six buttons. The view shows how many are in and not which. UP, DOWN, A and B all belong to the code here. C hides and HOME leaves, as everywhere. 15 seconds without a press give the code up and show the address again.
4. After the sixth press the badge shows the code once. B sends it, A enters it again, UP or DOWN leaves it.

The site may be out of reach. UP or DOWN on the QR code leads to the round's list, with the badge's own cards as a second way, the same as offline. The replies to a code are those to an answer below; after `NOT RIGHT`, B opens the answer view again.

While the address or the code is shown, Citizen asks `hello` every 5 seconds. A look that gets no reply changes nothing, and the next one follows. When the game, the worker or the session has ended, the view drops the address and the code and says so. After a changed mode it drops them and shows the menu. Presses are ignored for 1.5 seconds after that, so that a button that was meant for the code does nothing.

After 180 seconds without a press the view goes back to the name card, also while a player solves on the phone. The way back: B for Games, **Capture the flag**, the player's name and the round. That shows the QR code again, and B there, or **Code from the phone** on the round's list, opens the answer view. A round keeps its seed until the session ends, so the code on the phone still counts.

If no worker runs, no game is on or the settings are not valid, the entry says so and the rest of Citizen works.

### Privacy

- A QR code holds the address that the worker sends and nothing else, so never a nickname.
- Names and points are on the leaderboard, which anybody with the badge in hand can open.
- When the worker ends or restarts, the app forgets session, answers, invitation and the address and code of a phone round. It keeps a seed only inside that address, while the round is open. It does the same when the view is left, and that includes C and HOME.

## The inbox

In the image `tufty2350-ctf` visitors can leave the wearer a note and a contact in the [mailbox](ctf-mailbox.md). [`apps/citizen/inbox.py`](../apps/citizen/inbox.py) shows them. Citizen loads it when it is opened. In an image without the mailbox, such as V1, there is no envelope and no entry. The inbox needs no worker and no network.

### The envelope

While messages are unread, the name card shows an envelope and their number. It shows no sender, contact or preview. Games, the break screen and hidden mode show nothing. Citizen reads the number when the card comes back and after HOME. While the card shows, `watch()` and `EV_MAIL` report a change, so Citizen does not poll. A number that cannot be read shows no envelope.

### Reading

On the name card press B for Games, UP once to **Inbox** and B. Set the PIN first, in Settings, **Citizen inbox** ([install guide](ctf-install.md#set-the-pin)).

| Screen | Up / Down | A | B | C |
| --- | --- | --- | --- | --- |
| PIN | A star | A star | A star | Check the PIN. With fewer than 4 presses, back to Games. |
| List | Choose | Games | Open | Hide |
| Message | Scroll | List | Delete | Hide |
| Delete it? | UP deletes, DOWN does nothing | Keep it | | Hide |
| Error | | Back | Again or delete, where shown | Hide |

The PIN screen tells of a wrong PIN, of the minutes left after five wrong ones and of a missing PIN. A visitor can press these buttons, so nothing about the messages shows before the right PIN.

The list has six messages on a page, the newest first: number, `NEW` if unread, and whether there is a note, a contact or both. An open message shows the contact and then the note, split at its line feeds and wrapped. Every character outside 0x20 to 0x7E shows as `?`. A contact is text only. Citizen opens nothing and makes no code of it. A message is marked read when it is shown.

Deleting takes two different buttons, B and then UP, so one press never deletes. UP counts only once the question is on the panel. After a deletion the next older message is selected, or the next newer one. A message that arrives does not move the selection.

### Hiding

C (except on the PIN screen), HOME, an app switch, sleep, USB disk mode and 60 seconds without a press leave the inbox. For C and the 60 seconds, Citizen puts a blank frame on the panel first, then drops the text and locks the mailbox. For the others the shell draws over the message, and Citizen puts up the blank frame when it comes back. When the mailbox has locked itself and answers `EACCES`, the PIN screen shows again and not an error.

`unlock()`, `mark()` and `delete()` write to flash on core 0, whose [stack is short](ctf-flash.md#the-store-and-the-mailbox). `main.py` makes them from its timer callback, after the screen is drawn and only while no event waits. HOME or C that came first therefore drop the call.

### Errors

| Screen | Cause | Way on |
| --- | --- | --- |
| `NO STORAGE` | `ENODEV` | Back or again |
| `GONE` | `ENOENT` | List |
| `DAMAGED` | A message cannot be read | List, or delete it |
| `NOT SURE` | A deletion failed | List |
| `NOT CHECKED` | The PIN could not be checked | Back or again |
| `CANNOT READ` | The list cannot be read | Back or again. Settings, Citizen inbox can reset. |
| `NO MEMORY` | `MemoryError` | Back or again |
| `NOT MARKED AS READ.` | The mark failed. The message stays. | |

No text, contact or PIN goes into a log, event, IPC message or file.

### Memory

On a 64-bit host, loading `inbox.py` takes about 9,500 bytes, which stay until Citizen ends. A list of 50 messages adds about 1,100 bytes and the longest open message about 1,700 in all. Leaving the inbox frees them.

## For the next author

### Another entry of the menu

An entry of `GAMES` in `main.py` whose last field is `None` is a view and not a game. `load_game()` returns its class. The inbox is another one, listed only with the mailbox. `main.py` keeps the buttons, the timer and `present()`, and uses this of a view:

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
| `raw` | Every press reaches the view, C too. The PIN screen sets it. |
| `pending`, `worked(result)` | A function and its argument that `main.py` calls from its timer callback, and what it returned or raised |
| `mail()` | `EV_MAIL` came |

HOME and the full-queue rule are the same as for games and never reach the view. So is C, unless `raw` is set.

### One timer

`main.py` sets its one timer to the earlier of `due` and the idle time. A view has one `due`, because it does one thing at a time: show that a request takes long, repeat it after `busy`, look for changes, or count a second.

The idle time is 180 seconds, not 30, because reading cards and typing a name take minutes without a press. Every button starts it again. Replies and looks for changes do not.

### Requests

- `lookup("ctf")` and `hello` come first, every time the view is opened. All requests go to that token. `MISSING` or `PEER_GONE` clears everything.
- One request is outstanding. An answer has a timeout of 15 seconds, everything else 4.
- After `busy` the same request goes out again each second, five times. Then the player decides.
- A button, C or a new request cancels the old one. A reply counts only if its number is the current one.
- The address of a phone round, its answer view and the entered code ask `hello` every 5 seconds.
- The leaderboard asks `hello` every 5 seconds and reads its page again if `rev` has changed. The invitation asks `invite` every 5 seconds. All of these happen only while they are shown, and nothing is drawn without a change. No other screen asks by itself, except up to five times while the worker is not ready.

### Lack of memory

Any callback can fail. If the view fails, it shows `NO MEMORY`. If a drawing fails, the old screen stays and the app tries again after 100 ms. If `main.py` itself fails, the button may be lost. The app then does what it does after a full queue: it shows the name card, or the break if the button was C.

One case remains, as for every client in V1: a reply is decoded before the app is called.

## Tests

```sh
nix build -L .#checks.x86_64-linux.citizen-ctf-tests
```

[`test_ctf.py`](../tests/citizen/test_ctf.py) runs Citizen under the real shell with the real worker and store on the fake flash. Two players solve every round with buttons, also in a phone game through the address and the code. One hotspot game runs the real worker on [`fake_znet.py`](../tests/ctf/fake_znet.py). For the other hotspot cases a small service that follows the [contract](ctf-interfaces.md#the-service-ctf) stands in for the worker. Each presented frame must fit the panel. [`ctf_frames.py`](../tests/citizen/ctf_frames.py) reads every QR code with ZXing-C++ and ZBar. `--pictures DIR` writes the fullest frame of each kind of screen as a PNG:

```sh
python3 tests/citizen/ctf_frames.py <log of test_ctf.py> --pictures <folder outside the repository>
```

[`test_ctf_mutants.py`](../tests/citizen/test_ctf_mutants.py) plants one defect at a time and requires the test to fail for its reason.

The host has a virtual clock, takes turns between the cores and never runs out of memory by itself. The memory case raises the error at chosen places.

The inbox has its own check:

```sh
nix build -L .#checks.x86_64-linux.citizen-inbox-tests
```

[`test_inbox.py`](../tests/citizen/test_inbox.py) runs Citizen under the shell of the CTF image with the real store and mailbox. It checks every way of hiding by reading the presented frames and walking the app's variables for the synthetic texts. It also counts the Python frames down to each write. [`test_inbox_mutants.py`](../tests/citizen/test_inbox_mutants.py) plants one defect at a time.

## What still needs a badge

- The time to load `ctf.py` and to draw each screen, and how late C and HOME act meanwhile.
- `hello` and a right answer with real flash, with the worker on the other core.
- The free heap with a full season and two sessions.
- The invitation scanned with Android and iOS, and the same view with the worker's real hotspot game (CTF14).
- The QR code of a round scanned with an iPhone and an Android phone, with the real site, and a whole round played: solve it, then enter the six buttons (CTF29). Whether 15 seconds without a press are right.
- Whether first-time players can write a name and read the cards, and whether 180 seconds are right.
- HOME, sleep, a dimmed display and USB disk mode during a round.
- Inbox: the time to load `inbox.py` and to draw, and how long `unlock()`, `mark()` and `delete()` hold up the buttons.
- Inbox: `stack_peak` of `_zeniba.stats()` after an unlock and a delete.
- Inbox: the free heap with 50 messages and the CTF worker running.
- Inbox: whether the envelope and messages can be read on the panel, and whether a wearer can enter the PIN with the real buttons.
- HOME, sleep and a dimmed display with an open message.
