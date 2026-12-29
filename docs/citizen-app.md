# The Model Citizens badge app

`apps/citizen` is a foreground app for the 40C3 badge: a name card, up to seven contacts as QR codes, three games, the players' view of a [CTF](ctf-citizen.md) and a break screen. The [proposal](40c3-badge.md) describes the design. This page covers installing it, the settings file and what the buttons do.

No badge has run this app. [What still needs a badge](#what-still-needs-a-badge) lists the open checks.

## Install

1. Copy the example settings into the app folder:

   ```sh
   cp docs/40c3-badge.example.json apps/citizen/settings.json
   ```

   Git ignores that file. Keep your real settings out of commits.
2. Edit `apps/citizen/settings.json` as described below.
3. Open USB disk mode from the launcher, or press RESET twice within a second, and copy the whole `apps/citizen` folder to the drive's `apps/` folder.
4. Eject the drive. The badge restarts.
5. Press A on Model Citizens in the launcher. To start it with the badge, choose it in Settings, Boot apps.

To change your details later, edit `apps/citizen/settings.json` on the drive and eject. The app reads the file each time it is launched. Resuming it after HOME does not read the file again.

Anyone with a cable can read the drive. Leave a private value out of the file. `"enabled": false` hides it from the screen only.

## Settings

The file is UTF-8 JSON, read strictly. A missing or extra comma, or a field given twice in one entry, makes the whole file invalid.

| Field | Value |
| --- | --- |
| `name` | Required. The app shows it exactly as written or not at all. |
| `topics` | A list of lines for the name card, each 1 to 26 printable ASCII characters |
| `motion` | `true` moves the artwork, and so does leaving the field out. Any other value keeps it still. |
| `contacts` | A list of entries with `service`, `enabled` and `payload`, in the order the badge shows them |

The example and the CTF drive start with every contact disabled. In `apps/citizen/settings.json`, replace the example payload with your own link and set that entry to `"enabled": true`. Eject the drive and relaunch the app. If no enabled contact is valid, Up or Down shows a hint on the name card. It goes away after a few seconds, or when you press A.

The badge shows a contact only if `enabled` is the literal `true` and `payload` has the form of its service. It never trims or changes a payload.

| `service` | `payload` |
| --- | --- |
| `Email` | `mailto:pixel@example.org`, one address with no subject or other fields |
| `GitHub` | `https://github.com/pixel`, a profile and no repository |
| `Signal` | The link that Signal shares: `https://signal.me/#eu/` and 64 characters, or `https://signal.me/#p/` and the number from `+` on |
| `Discord` | `https://discord.gg/` or `https://discord.com/invite/` and the code, or `https://discord.com/users/` and the 17 to 20 digit ID |
| `Telegram` | `https://t.me/` and a username, a `+` invite, `joinchat/` and an invite, or a number from `+` on |
| `Matrix` | `https://matrix.to/#/@pixel:example.org`, with a port or `?via=` servers if the link has them |
| `Instagram` | `https://www.instagram.com/pixel_40.c3/`, with or without `www.` or the final slash. Remove any query string from a shared link. Pages of the site such as `/p/`, `/reels/` or `/explore/` are not profiles and are refused. |

A mail or Matrix server must be a domain name such as `example.org`, not an IP address. The check covers the form only. Scan each code to find out whether it leads to you.

The app skips a topic or contact it cannot use and says nothing about it, so step through your contacts after an edit. If a service is listed twice, only its first entry counts, even when that entry is disabled.

The app shows a setup prompt, with no name and no contacts, when it cannot use the file:

| Prompt | What to do |
| --- | --- |
| `NO SETTINGS.JSON FOUND` | Copy the file into `apps/citizen` |
| `SETTINGS.JSON NOT VALID` | Fix the JSON. A missing or extra comma is the usual cause. |
| `NAME IS MISSING` | Set `name` to a line of text |
| `USE A SHORTER NAME` | The name is too wide, or the badge font lacks one of its characters |

## Buttons

| Screen | Up / Down | A | B | C |
| --- | --- | --- | --- | --- |
| Name | First / second contact | Next topic | Games | Hide |
| Contact | Previous / next | Name | Name | Hide |
| Games | Previous / next | Name | Play | Hide |
| Result | | Games | Next level, or the same map again after a loss | Hide |
| Break | | | | Name |

In a game, UP, DOWN, A and B play and C hides. The game picker lists the controls. Hiding ends the game.

After the three games Games lists the CTF, which has [its own page](ctf-citizen.md). It needs the package `ctf`. Without it, the entry says that no CTF runs. In the image `tufty2350-ctf` the [inbox](ctf-citizen.md#the-inbox) follows it, and the name card shows an envelope for unread messages. The inbox has other buttons.

C wins when it is pressed with other buttons. Every other combination does nothing. Contacts, the picker and results return to the name after 30 seconds without a press, a game after 90 seconds and the CTF after 180. HOME opens the launcher. Resuming the app shows the name, or the break screen if you were on a break.

If the badge dims or blanks its screen, the first press only lights it. Check [display settings](display-settings.md) before you wear it.

## Modules

`main.py` owns the screens, the buttons, the one timer and every `present()`. `settings.py` reads the file. The other modules only draw or hold game state, and `main.py` imports each one when it first needs it:

| Module | Interface |
| --- | --- |
| `cart` | `card(board, name, topic, frame)` draws the name card, `quiet(board, name)` the break screen, `fits(name)` says whether the name can be shown, `envelope(board, count)` marks unread messages on the card. `topic` is `None` without topics. `frame` is 0 to 39 at 8 a second, always 0 with motion off. |
| `cqr` | `draw(board, payload)` draws the code in the left 120 x 120 pixels. `False` means that the payload does not fit. |
| `escape`, `runner`, `circuit` | `Game(level, seed)` with `press(mask)`, `draw(board)` and `result()`, which is `None` or `(won, lines)`. `runner` also has `advance(ms)`. |
| `ctf` | `View(time, reply)`, the [CTF](ctf-citizen.md#for-the-next-author). A view has several screens and may send IPC requests. |
| `inbox` | `View(time, reply)`, the [inbox](ctf-citizen.md#the-inbox). |

The app does nothing while more events are queued behind the one it is handling. After a Home hold the queue delivers the presses made before it first and `EV_RESUMED` last, so the app drops those presses.

The queue holds eight events. The shell does not notice when a full queue refuses one, whether that is `EV_RESUMED` or a press. The app therefore treats a queue that was full as a resume, leaves any contact or game and drops the presses in it:

- On a break it stays on the break. If you pressed C to end the break, press it again.
- Elsewhere it opens the break screen if C was among the presses, even if that C came before a hold, and the name card if not.
- A press that the full queue refused never reaches the app. If that was C, the name card shows instead of the break screen, but no contact does.

The app has at most one `_zeniba.after()` timer, and none on a break or on a still name card. It draws only when `_zeniba_board.ready()` says that the last frame has left. While the panel is busy it leaves an animated frame out and tries a new screen again every 10 ms, so buttons keep working. A retry draws the screen that is current by then. The firmware publishes `ready()`, but the [author guide](author-guide.md#the-board-api) does not list it.

## Tests

`nix flake check` and the `host-apps` job of CI run six checks of the app. They need no badge. Each builds on its own, for example:

```sh
nix build -L .#checks.x86_64-linux.citizen-smoke-tests
```

| Check | What it runs |
| --- | --- |
| `citizen-app-tests` | The settings reader and `main.py`, with doubles for the artwork, the QR encoder and the games |
| `citizen-game-tests` | The artwork and the rules of each game, on CPython and on the pinned MicroPython. It also rebuilds `jersey10.bin` from the pinned font and compares it. |
| `citizen-qr-vm-tests`, `citizen-qr-shell-tests` | The QR encoder, see [QR codes](citizen-qr.md#tests) |
| `citizen-smoke-tests` | The whole app with its real modules under the real shell, loader and supervisor |
| `citizen-ctf-tests` | The [CTF view](ctf-citizen.md#tests) with the CTF's real worker and store |

### The foreground

```sh
nix develop -c env PYTHONPATH=tests/citizen python3 -m unittest test_settings test_app test_vm
```

This runs the three files of `citizen-app-tests`. It skips `test_vm.py` unless `CITIZEN_MICROPYTHON` names the launcher fixtures' MicroPython port.

- `test_settings.py` covers the settings reader.
- `test_app.py` drives `main.py` on a virtual clock with doubles for the firmware, the artwork, the QR encoder and the games.
- `test_vm.py` repeats the reader's cases on the pinned MicroPython. It also runs the app under the real shell, loader and supervisor to check the order of events around HOME.

Do not run `unittest discover` on the whole folder. The QR tests need NumPy and MicroPython modules that the development shell does not have.

### The whole app

`test_smoke.py` plays six rounds through the buttons. A round loses, replays and wins each game, starts its second level, and leaves a running game with C and with HOME. It opens a code after each game, steps through all five enabled contacts, and lets the contact screen, the picker and a puzzle time out. The clock is virtual, so every run is the same. The test checks:

- Every frame the app presents is one it may show. A contact frame must hold the exact code of an enabled contact. The sixth contact in the settings is disabled and must never show.
- A break frame holds the name and nothing else. For 100 seconds of a break no timer exists and nothing is drawn, and only C has an effect.
- HOME from a game or a contact comes back to the name, and from a break to the break.
- The app never has more than one timer, and starts no worker.
- The heap in use on the name card stays within 512 bytes from the second round to the last, after a collection. The first round loads the modules.

Six planted defects, among them a kept game, a timer that is not cancelled and a contact left open after HOME, must each fail it.

The heap is that of a 64-bit host, so the test shows that nothing accumulates and not how much the badge needs. The stand-in for the display is always ready and callbacks take no virtual time, so it says nothing about speed.

## What still needs a badge

| Question | Status |
| --- | --- |
| How long each game and the QR encoder take to load and draw, and how late C and HOME respond meanwhile. Both wait for the running callback. | Not run |
| Frame time on the name card and in Packet Runner, which the app draws every 40 ms | Not run |
| HOME, resume, the first press after a blank, and Screen off on every screen | Not run |
| Changed settings after an eject | Not run |
| Every enabled code scanned with Android and iOS | Not run |
| The name read at two metres | Not run |
| Memory after many rounds of games and codes | Not run |
| Battery life with motion on and off | Not run |
