# CTF Controls (CTF08)

[`apps/ctf/main.py`](../apps/ctf/main.py) is the wearer's app for the [Model Citizens CTF](ctf.md). It starts and stops the game, changes the settings and shows how a phone joins. It is a client of the [worker](ctf-worker.md) and uses only the requests of the [contract](ctf-interfaces.md#the-service-ctf).

It offers the modes `hotspot`, `phone` and `offline`.

A phone game uses the puzzles on a web site and leaves the badge's radio off. It needs a real site address in [`settings.json`](ctf-settings.md#site), which is changed over USB. With a placeholder address, the first screen says so and **Start game** starts nothing. A start asks no question. Players get in through the invitation that Citizen shows.

A hotspot start can take 30 seconds. Controls says that the hotspot is starting, waits up to 45 seconds and keeps B for Stop. If the start fails, Controls shows the worker's reason. If the network is lost during a game, the join screen drops the key and says that Stop and a new start bring it back. Everything here was tested on the host, the hotspot with a fake radio. Nothing has run on a badge.

## For the wearer

In the launcher, B on **CTF Controls** starts the worker and A opens Controls. No game starts by itself.

| Screen | What it does |
| --- | --- |
| First screen, no game | What is not ready comes first, with the reason. Then **Change settings**, **Start game** and **Reset season**, then what is ready. |
| First screen, game on | **Join screen** (hotspot), **Invitation** and **Site address** (phone), **Scores**, **New players** (open or paused), **Messages** (hotspot, on or paused) and one row **End** for each player |
| Settings | A changes the selected row, B saves, C goes back. Changes wait in the worker until they are saved or undone. |
| Scores | Rank, name and points, five a page. The board exists only during a game. |
| Join screen | A goes through three pages: the Wi-Fi code, the code of the page, and both as text with the key |

**Stop CTF.** B on every screen of a running game, then A. It also works while a start is under way. The result lists sessions, web page, hotspot and worker, each as ended or not verified. If something is not verified, the screen says to press HOME, open Processes, select the row `WK` and press B, or to switch the badge off. `WK` is the worker. The row `FG` has the same name and is only this app: ending it leaves the worker and the hotspot running. If HOME cuts a stop off and the worker is gone afterwards, Controls says that the stop was not verified and gives the same advice. To play again, press HOME, then B and A on CTF Controls in the launcher.

**Questions.** The button that opens a question never answers it.

| Question | Yes | No |
| --- | --- | --- |
| Start the hotspot, with its name and channel | UP | C |
| End the session of a named player | UP | C |
| Reset the named season | UP, three times | Any other button |
| Stop CTF | A | C |

A press counts only if the question was on the display before it. A held button is one press. Two buttons at once mean nothing. A question goes away after 30 seconds and with HOME. The press that lights a dark display does nothing else.

**Settings.** The points of a challenge go through off, 5, 10, 15, 20, 30, 40, 50, 75 and 100. One challenge always stays on. **Season** takes the next name, so `hamburg-1` becomes `hamburg-2`. Other points and names can be written to [`settings.json`](ctf-settings.md) over USB, as can the hotspot's name and channel and the site address, which are only shown here. Points are fixed once someone has scored in a season. If they differ, the start is refused, and the way on is the next season or a reset.

**The key.** Only the join screen shows the hotspot's key. Controls drops it when that screen is left, for Stop too. HOME covers the screen at once, but a held app does not run, so the key stays in its memory until the app is resumed or replaced.

## For the next author

- One request is outstanding at a time, and leaving a screen cancels it. An answer therefore always belongs to the screen that is shown. After HOME, a full event queue or a lack of memory, Controls drops everything, looks the service up again and asks `hello`.
- `hello` is asked once a second. The first screen loads `ready` without a game, `get` in a hotspot game and `site` in a phone game. Settings asks `site` after each `get`.
- A change that is answered with `busy` is sent again up to ten times, one second apart. `save`, `reset` and `start` get 15 seconds, a hotspot start 45, other changes and `stop` get 5. After that Controls says that it may still be done and shows the state.
- `stop` counts as clean only if `sessions`, `listeners` and `radio` are all true and the service is gone within 3 seconds. `why` is shown under the rows.
- A sixth row of `ready` is shown without a change here. `ADVICE` can hold a line about what to do.
- The Wi-Fi code has two pixels a module if its text is longer than 42 bytes, and three up to there. 18 bytes are fixed, so a name and a key of 12 characters each just fit. That matters for the choice of the key's length, because [codes with two-pixel modules](citizen-qr.md) are the ones in doubt.
- `cqr.py` is a copy of Citizen's, because an app cannot import from another package. The check compares the two files.

`main.py` has a limit of 65,536 bytes like every package file. The package is on the FAT volume, so no image contains it.

## Tests

```sh
nix build -L .#checks.x86_64-linux.ctf-controls-tests
```

[`test_controls.py`](../tests/ctf/test_controls.py) presses the buttons under the real shell, with the real worker and store on the fake flash, and for the hotspot also on [`fake_znet.py`](../tests/ctf/fake_znet.py). A fake worker gives late, wrong and missing answers. Every frame is checked: no text leaves the panel, is cut or covers another. With `PICTURES=<file>` in the environment it writes the draw calls of the named screens. [`test_controls_mutants.py`](../tests/ctf/test_controls_mutants.py) plants about one defect for each safety rule.

## Open badge evidence

None of these has been measured.

- A real hotspot start and Stop, how long the start takes, and that the access point is gone after Stop.
- The time from B and A to the end of the worker, also during a start, an award and a save.
- Scans of both codes with an Android phone and an iPhone, with a short and a long name.
- The time to draw a code. Buttons wait for it.
- HOME, resume, sleep, USB mode and a dark display on every screen.
- Readability at arm's length, and whether UP is easy to find for the questions.
- Free memory with Controls in front, a full season and two sessions.
