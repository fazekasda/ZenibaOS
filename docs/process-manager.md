# Process manager and Home (U02)

U02 freezes [`zeniba_procman.py`](../experiment/procman/zeniba_procman.py) into the image on top of the U01 launcher. On an ordinary boot the shell imports it and calls `attach(shell)`, which adds three things: launcher row 100, "Processes"; the one Home hook; and a notice hook that redraws the Processes screen while it is shown. The Processes screen shows both supervisor slots, the foreground and the worker, with each instance's generation, phase, owner or queued event count. B stops the selected slot through `sh.stop_slot()`, so the stop is expected and opens no error screen. A on a held foreground resumes it. The Home hook implements pause: it records the memory and IPC figures of the held foreground and returns False, so the shell opens the launcher and the app stays held until A on it in Processes.

No badge has run this image. Every figure and behaviour claim in this document comes from the host tests, the artifact audit and the image build described below.

## Processes (row 100)

`attach()` registers the screen under the mode name `procs` with `sh.add_screen()`, then the row with `sh.add_row(100, "Processes", _open, _detail)` (zeniba_procman.py:207-208). Row 100 is in the range U02 owns, 100-199. The detail line summarises both slots (`_detail`, zeniba_procman.py:201).

The screen draws one row and one state line per slot (`describe()`, zeniba_procman.py:66-81):

- Row: the tag `FG` or `WK` and the label (or the package id, or `?`) on the left, the supervisor generation on the right, for example `FG Holder` and `#1`. A long label is cut with `..`, the generation never is. A free or stale slot shows `FG -` and `free`.
- State, on up to two lines: the phase from `_zeniba.phase()` (`free`, `starting`, `running`, `held`, `stopping`). The worker line adds its owner, `owned by <label>` when the foreground generation matches, or `independent` (zeniba_procman.py:50-56). The foreground line adds `q<N>`, the events queued for it, only when that count is non-zero (zeniba_procman.py:78-80).

The focus bar and its `>` follow the selected slot. The key strip names only what works now (zeniba_procman.py:170-176): `A RESUME` while FG is selected and held, `B STOP` while the selected slot holds an instance, and `C BACK`, with `HOME BACK` beside it when there is room. The keys themselves did not change. [Console design](console-design.md) describes the parts.

A stop or start notice changes what the screen shows, a queued count or a phase, so the notice hook (`notice()`, zeniba_procman.py:122-129, registered at zeniba_procman.py:210) marks the screen dirty while the mode is `procs` and the shell redraws it on its next step. In any other mode the notice is the launcher's and nothing happens here.

The keys (`ProcScreen.key()`, zeniba_procman.py:179-189):

- UP or DOWN toggles the selection between FG and WK and clears the message.
- B stops the selected slot.
- A resumes a held foreground when FG is selected; with WK selected it shows `Select FG to resume` and does nothing else.
- HOME or C returns to the launcher with `sh.open_launcher("")`.

## Stopping

Every stop goes through `sh.stop_slot(slot, gen)` (zeniba_procman.py:137). The shell runs it as system code: it registers the expected stop, and for the foreground it also registers the worker when that worker's owner is the foreground generation (zeniba_shell.py:1228-1239). The supervisor stops the owned worker with reason `OWNER_STOPPED` (3), so stopping the foreground stops its owned worker too; the host test asserts both notices, `REQUESTED` for the foreground and `OWNER_STOPPED` for the worker (procman.py:167-168).

The stop is expected, so it opens no error screen: the shell's reason stays clear and the screen stays on `procs` (asserted in procman.py:136-138 and 169-171).

`stop_slot()` gives the stop `STOP_MS = 3000` milliseconds to finish (zeniba_shell.py:112, 1228). If the slot still holds the instance after that, the shell logs `slot %d instance %d did not stop within %d ms` (zeniba_shell.py:1251) and `stop()` shows `#<gen> did not stop` on the Processes screen (zeniba_procman.py:139). A stop that the supervisor refuses is logged as refused and shown the same way. Pressing B on a free slot shows `Nothing to stop` (zeniba_procman.py:134-137).

## Home: pause and resume

The Home mechanism has four steps:

1. Latch. While an app is in front, a HOME press calls `_zeniba.press_home()` (zeniba_shell.py:887), which sets the supervisor's `home_latched` flag (firmware/src/supervisor/mod.rs:467-468).
2. Hold after the callback returns. The supervisor delivers a latched Home only when the foreground has no callback running (`settle()`, firmware/src/supervisor/mod.rs:717-731). It then marks the instance held. While held, the supervisor dispatches no further commands to the instance (firmware/src/supervisor/mod.rs:505).
3. `take_home()`. The shell's input loop calls `_zeniba.take_home()` every pass and receives the held generation once (zeniba_shell.py:889-893).
4. The hook. The shell calls `self.home(gen)`, which runs the one `home` hook with the foreground already held (zeniba_shell.py:917-927). U02's hook (`home()`, zeniba_procman.py:114-119) records the measurement and returns False, so the shell opens the launcher and the app stays held. This is pause: U02 ships pause/resume, not stop-on-Home.

While the foreground is held, what is kept:

- The module state. The host test resumes and checks that `z.modules(FG)["main"]` is the same module object, so its state is kept (procman.py:243).
- The owned worker and its generation. The worker keeps running and keeps its generation while the foreground is held (procman.py:225, 248).
- Queued events, up to 8. Events posted while the foreground is held wait in the supervisor's event queue, whose depth is `EVENT_QUEUE_DEPTH = 8` (firmware/src/supervisor/mod.rs:22; the lifecycle model uses the same `EVENT_QUEUE = 8`, experiment/lifecycle/zeniba_p08.py:71). The latch case holds a real queued burst: the first event runs and presses HOME from inside its callback, then two more are posted before the shell polls the press. When the hook takes effect, one burst event has run and two wait queued (procman.py:214-216), and the queued count never exceeds 8 (procman.py:224).
- Timers are not dispatched. The host test runs the held app for two seconds of virtual time and checks no timer callback runs (procman.py:223).

`resume()` (zeniba_shell.py:929-946) gives the display back: it calls `_zeniba.resume()`, so the app runs its queued events again, and then posts `EV_RESUMED` (`0x4202`, zeniba_shell.py:125) once, so the app can redraw. The host test asserts the burst order holds across the hold: the two held events arrive after the resume, then `EV_RESUMED` last (procman.py:245-246). On the Processes screen, A calls `resume_held()` (zeniba_procman.py:141-146): if the foreground is not held it shows `Not held` and changes nothing; if `_zeniba.resume()` fails it shows `Nothing to resume`.

Switching apps stops the held app and its owned worker: launching another app replaces the outgoing foreground (`REPLACED`, 4) and the supervisor stops the owned worker (`OWNER_STOPPED`, 3). An independent worker keeps running and keeps its generation across two switches; the host test asserts both halves (procman.py:265-289, `launch_foreground`, zeniba_shell.py:753).

Stop-on-Home is the fallback this task did not ship. The hook could stop the held foreground and return True instead. The host evidence meets the conditions pause needs: the queue is bounded at 8, timers stop while held, the module state and the owned worker are kept, and resume brings the same instance back with its queued events. Stop-on-Home stays the fallback if the badge shows unbounded memory growth while a foreground is held for minutes.

## Measurements

The `home` hook records one measurement per Home press (`measure()`, zeniba_procman.py:84-111): the held generation, its phase, the queued event count, the sixteen S01 IPC counters, and the heap. The IPC counters and the heap come from one `_zeniba.stats()` call: `ipc`, and the runtime's last heap sample, `alloc = heap_used` and `free = heap_total - heap_used`. The hook walks no heap ([HF13](v1-hardware-fixes.md#hf13--the-home-hook-keeps-its-budget)). On the badge each of `gc.mem_free()` and `gc.mem_alloc()` walks the allocation table of the 8 MB heap, about 46 ms a call, and `gc.collect()` takes 6 to 12 ms; the hook budget is 20 ms. The heap figures are therefore not taken at the press: they are the runtime's periodic sample, up to about 2 s old ([HF14](v1-hardware-fixes.md#hf14--the-runtime-walks-the-heap-every-50-ms)), and they include garbage not yet collected, so `alloc` can read higher, and `free` lower, than the live heap. This relies on HF14's `stats()`, which returns that sample with the key `heap_used` and does not walk the heap itself. Without the runtime (`sh.runtime` false) there is no sample, and `free` and `alloc` are 0. The list keeps the most recent `MEASURE_MAX = 16` records (zeniba_procman.py:33, 108-109). The host test prints two of them:

```
measure home: gen=1 queued=0 free=39810912 alloc=59686048 ipc=(1, 0, 5, 5, 1, 1, 0, 0, 0, 0, 1, 0, 0, 4, 4, 27)
measure held client: queued=4 ipc=(1, 0, 5, 5, 1, 1, 0, 4, 0, 0, 1, 0, 0, 4, 4, 27)
```

The first is the measurement the hook took when Home opened the launcher: generation 1, nothing queued yet at that moment. Its `alloc` counts the garbage the host run left since the last collection, so it is several times the 13.9 MB the same line read when the hook still collected. The second is taken after the client's worker was stopped while the client was held: 4 queued events, the endings the client will receive. In the IPC tuple, `queued` in the second line counts events waiting for the held foreground; the sixteen counters are, in order, the fields of `zi_stats_t` (firmware/runtime/zeniba_ipc.h:55-72): registered, unregistered, requests, taken, replies, results, timeouts, peer_gone, missing, busy, limit, stale_replies, abandoned, queue_max, records_max, bytes_max. `free` and `alloc` come from the host stand-in of `_zeniba.stats()`, whose heap sample is `gc.mem_alloc()` and `gc.mem_free()` of the unix MicroPython port, taken at most every 2 s of the virtual clock; they are host figures in host bytes, not badge figures. The badge figures are deferred to the hardware gate.

## Interfaces used

| Call | Used for |
| --- | --- |
| `sh.add_row(100, "Processes", ...)` | Registers the Processes row (zeniba_procman.py:208) |
| `sh.add_screen("procs", ...)` | Registers the Processes screen (zeniba_procman.py:207) |
| `sh.open_screen("procs")` | Opens the screen from the row action (zeniba_procman.py:198) |
| `sh.open_launcher("")` | HOME or C returns to the launcher; the shell also opens it when the hook returns False (zeniba_procman.py:181, zeniba_shell.py:927) |
| `sh.on("home", ...)` | The one Home hook (zeniba_procman.py:209) |
| `sh.on("notice", ...)` | Redraws the Processes screen when a notice arrives while it is shown (zeniba_procman.py:210) |
| `sh.procs` | Reads both slots' labels, generations and owner for the screen (zeniba_procman.py:53, 61) |
| `sh.stop_slot(slot, gen)` | B stops the selected slot (zeniba_procman.py:137) |
| `sh.resume()` | A resumes a held foreground (zeniba_procman.py:146) |
| `_zeniba.phase(slot)` | The phase line and the held check (zeniba_procman.py:74, 101, 144) |
| `_zeniba.occupant(slot)` | The generation of each slot, for display and for the stop (zeniba_procman.py:62, 134) |
| `_zeniba.owner(slot)` | The shell fills the worker's owner generation from it; the screen shows `owned by` or `independent` (zeniba_shell.py:476, zeniba_procman.py:52) |
| `_zeniba.queued(slot)` | The `q<N>` count and the measurements (zeniba_procman.py:78, 102) |
| `_zeniba.stats()` | The sixteen IPC counters and the last heap sample (`heap_total`, `heap_used`) in the measurements (zeniba_procman.py:97) |

## Host tests

`nix build .#checks.x86_64-linux.procman-host-tests` builds the MicroPython unix port, runs [`procman.py`](../experiment/procman/test/procman.py) against the shell, and runs the seventeen mutants of [`procman_mutants.py`](../experiment/procman/test/procman_mutants.py). The host runs the real Rust supervisor through `_zsv`, including `press_home` and `settle()`; only the C adapter is a Python stand-in, as described in [launcher.md](launcher.md#host-tests).

The cases:

- `attach: zeniba_procman attaches and adds row 100` - the extension attaches and the launcher rows are in order: Processes, USB disk mode, Storage and recovery.
- `processes: FG and WK with generation, package, phase and owner` - both slot lines show label, generation, phase and the owner.
- `processes: an independent worker` - an independently started worker shows `running independent`, and HOME returns to the launcher.
- `processes: B stops the selected worker through stop_slot(); REQUESTED, no error screen` - the worker stops by request, the slot frees, and no error screen opens.
- `processes: B on a free worker slot` - B says `Nothing to stop` and changes nothing.
- `processes: a refused stop reports it and changes nothing` - a stop the supervisor refuses shows `#<gen> did not stop` and leaves the worker in its slot on the Processes screen.
- `processes: stopping the foreground stops the worker it owns` - the foreground stops by request, its owned worker with reason OWNER_STOPPED, both slots free, no error screen, and the screen says what stopped.
- `processes: a notice redraws the Processes screen` - a stop notice redraws the screen while it is shown, and the screen stays up.
- `processes: a notice while the launcher is shown leaves it alone` - A notice while the launcher is shown keeps the launcher. The hook's mode guard only saves a redraw and is not observable from outside.
- `Home: the hook runs once the foreground is held and its callback has returned` - one Home took effect, the phase is held, no callback was running, one burst event ran and two wait queued, the launcher opened, no timer runs while held, the queue stays within 8, the owned worker keeps its generation, and the measurement records the held phase, the two queued events, the heap and sixteen IPC counters.
- `pause/resume: A on the held foreground resumes the same instance` - the same generation and the same module object run again, the burst order holds across the hold (the two held events arrive after the resume, then EV_RESUMED last), the timer runs again, and the owned worker kept its generation.
- `pause/resume: A on a running foreground does nothing` - A shows `Not held` and keeps the Processes screen.
- `pause/resume: A on the worker while the foreground is held resumes nothing` - A says `Select FG to resume` and keeps the foreground held.
- `resume row: A on the held package's row resumes the same instance` - the launcher's row for the held foreground reads `A RESUME`, not `A OPEN`, and A there resumes the same generation and module object, with its queued events running in order before `EV_RESUMED` and the owned worker keeping its generation and owner; B on the held row still launches the worker and leaves the foreground held; another package's row still launches and replaces the held one (`REPLACED`); an open `busy_begin()` section still refuses A there with "Busy; try again"; and A on a running foreground's row still opens a new instance.
- `switching apps tears down the outgoing owner; an independent worker keeps its generation` - replacing the foreground stops it (REPLACED) and its owned worker (OWNER_STOPPED); an independent worker keeps its generation across two switches.
- `measurements: launcher-open memory and queued IPC (host figures; badge figures deferred)` - one IPC round trip, then four slow requests; after the worker is stopped while the client is held, the queued endings show on the screen, and after resume the client receives PEER_GONE (-5) for each of the four.
- `measurements: MEASURE keeps only the last MEASURE_MAX records` - twenty measurements go in, sixteen come out, the newest sixteen generations, oldest first.
- `Home: the hook walks no heap; it records the runtime's last heap sample (HF13)` - procman's `gc` is replaced by a fake that charges the badge's costs to the virtual clock and counts every call: `mem_free()` and `mem_alloc()` 46 ms each, as measured, and `collect()` 140 ms, about the whole hook in session 2 (the badge measured 6 to 12 ms for a collection). `_zeniba.stats()` is wrapped to return a heap sample whose peak differs from its `heap_used`. A HOME press through the shell must make no call to the fake, read `stats()` once and log no `hook of zeniba_procman took` line. The record holds exactly gen, phase, queued, ipc, free and alloc: the held phase, the queued count, the IPC counters of that `stats()`, `alloc = heap_used` and `free = heap_total - heap_used`. The console line keeps its format. The fake runtime's own `stats()` gives `heap_used`, `heap_total` and `heap_peak_used`.
- `Home: without the runtime the record holds no heap figures` - with `sh.runtime` false, `measure()` records `free` and `alloc` as 0 and an empty IPC tuple.

The mutants, each of which must fail a designated check:

- `Processes row not registered` removes the `add_row` call; `case_attach` fails on `rows in order`.
- `owned worker shown as independent` removes the owner branch of `describe()`; `case_display` fails on `Processes shows the worker owned by Holder`.
- `stop bypasses the supervisor` replaces `sh.stop_slot()` with a direct `_zeniba.stop()`; `case_stop` fails on `no error screen`.
- `Home not latched` calls the hook directly instead of `press_home()` (in `zeniba_shell.py`); `case_latch` fails on `the home hook runs with the foreground held`.
- `resume without the held check` removes the `PHASE_HELD` test; `case_pause_resume` fails on `A on a running foreground keeps the Processes screen`.
- `R14: measure records the worker's queue count` records the worker's queued count instead of the foreground's; `case_latch` fails on `Home recorded the held phase, the two queued events`.
- `R3: the measurement bound removed` drops the `MEASURE_MAX` trim; `case_measure_bound` fails on `MEASURE_MAX bound`.
- `R11: a refused stop reports success` drops the failure message; `case_stop` fails on `did not stop`.
- `R9: the Nothing to stop guard dropped` drops the free-slot guard; `case_stop` fails on `Nothing to stop and changes nothing`.
- `R10: A on the worker resumes the held foreground` drops the selection check on A; `case_pause_resume` fails on `Select FG to resume and keeps it held`.
- `N6: the notice hook not registered` drops the `on("notice")` registration; `case_notice_redraw` fails on `a notice redraws the Processes screen`.
- `N2: the notice hook draws immediately` calls `sh.draw()` instead of setting `sh.dirty`; `case_notice_redraw` fails on `the notice hook only marks the screen dirty`.
- `N3: measure records the held phase` stores the held constant instead of the live phase; `case_measure_bound` fails on `measure records the live phase`.
- `HF13: the Home hook collects garbage` puts the `gc.collect()` back at the start of `measure()`; `case_home_no_walk` fails on `the Home hook does not collect or walk the heap`.
- `HF13: the Home hook reads the heap with gc.mem_free() and gc.mem_alloc()` puts those two calls back; `case_home_no_walk` fails on the same check.
- `HF13: alloc records the heap peak, not the last sample` takes `heap_peak_used` for `alloc`; `case_home_no_walk` fails on `with free and alloc from stats()`.
- `HF13: without the runtime the hook reads the host heap` takes `gc.mem_alloc()` when there is no runtime; `case_home_no_walk` fails on `without the runtime free and alloc are 0`.

There is no mutant for "owned worker not stopped on replace" here because the supervisor does that, not the shell extension. The teardown is asserted in `case_switch`: the test checks the OWNER_STOPPED notice for the owned worker and the free worker slot after the replace.

### Results

From a run on the build host, 9 December 2026, at commit `5b5ded5` (PR #24 branch; squash-merged as `92827c8`) (based on `main` at `2e41322`):

```
90 checks
procman: ok
mutants: 13 passed of 13
procman host tests: ok
```

The U02 follow-up added checks only; the image figures below are unchanged because no frozen module changed.

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-u02-procman` runs [`audit.py`](../experiment/procman/audit.py) against the built image and compares it with the U01 launcher image. The audit checks, without running anything: the identity (board name and version string); the S02 layout tool on both images and the firmware growth, at most 65536 bytes; that the frozen code is the tested source, every string constant of `zeniba_procman.py` and `zeniba_shell.py` in the image and both module names frozen; that no function changed size and none was added; and that static SRAM is U01's. All 16 report lines are `ok`.

| Quantity | U01 | U02 | Change |
| --- | --- | --- | --- |
| `.text` | 863,524 B | 863,524 B | +0 |
| `.rodata` | 675,116 B | 677,372 B | +2,256 (frozen bytecode) |
| `.data` | 26,084 B | 26,084 B | +0 |
| `.bss` | 203,876 B | 203,876 B | +0 |
| `.uninitialized_data` | 16 B | 16 B | +0 |
| Firmware partition use | 1,566,116 B | 1,568,376 B | +2,260 |
| Firmware partition free | 531,036 B | 528,776 B | -2,260 |
| Static SRAM | 229,976 B | 229,976 B | +0 |

The U01 free figure is the one published for U01 `c4b0168c...` in [launcher.md](launcher.md#image-audit); the U01 image this audit compares with has that SHA-256.

The U02 UF2 built on 9 December 2026 from commit `13d568d` (PR #22 branch; squash-merged as `2e41322`) (based on `main` at `1135e01`):

- SHA-256: `6778325ccfcc8ca8155818da2a20123a2aeb930821c329c1f3d965e2fcaf71f9`
- Size: 3,137,536 bytes

The U01 image it extends: SHA-256 `c4b0168ccfb84ce500cefcf32614fe2af21ae47a8a209235492c72ae04ae5589`. The frozen `zeniba_shell.py` is byte-identical to U01's, SHA-256 `a1b2ed87765ae3823bc8abd941d9cbd1ee42a9a09773aaaeb274eefd29016506`.

## Commands

```sh
nix build .#tufty2350-u02-procman                            # image; fails on a layout violation
nix build .#checks.x86_64-linux.procman-host-tests           # host fixture and mutants
nix build .#checks.x86_64-linux.tufty2350-u02-procman        # artifact audit against U01
nix flake check                                              # everything
```

## What still needs a badge

No badge has run this image. The table lists what the host evidence cannot answer.

| Question | Status |
| --- | --- |
| Does the latch hold its timing with core 1 running a long callback? | Open. The host build of the Rust supervisor delivers the latch, but both slots run on one thread, so a press while a core-1 callback is in flight is not exercised. |
| Does memory stay bounded while a foreground is held for minutes? | [Session 3](evidence/v1-hw-session-3.md) H7.08 measured 32 B of median growth over ten minutes. Clock resumed. |
| Do IPC endings queue correctly on the real S01 table while held? | Open. The host stand-in for `zeniba_ipc` counts queued endings; the real table's behaviour on the badge is unmeasured. |
| How long does the Home hook take on the badge against `HOOK_SLOW_MS = 20` (zeniba_shell.py:104)? | Session 2 measured 139 to 151 ms. Session 3 still measured 136 ms after the `gc.collect()` was gone: `gc.mem_free()`, `gc.mem_alloc()` and the heap walk in `_zeniba.stats()` took about 46 ms each. The hook now walks no heap and reads the runtime's last heap sample ([HF13](v1-hardware-fixes.md#hf13--the-home-hook-keeps-its-budget), with HF14); H5.05, H7.07 and H7.08 passed after the fix without a slow-hook warning. The H7.07 median to the sent frame was 124.8 ms. |
| What happens to a held foreground when more than 8 events are posted? Which are dropped, and does the app survive? | Open. The host test only checks the queue stays within 8; overflow is not tested on the host either. |
| How long passes between a Home press and the launcher drawing? | Open. The host runs on a virtual clock, so no badge delay is measured. |
| Is the Processes screen legible on the panel? | Open for the UI01 layout. The host checks its draw calls for overlap, width and contrast ([console design](console-design.md#checks)); no badge has shown it. |
| What are the real stop times? | Open. `STOP_MS = 3000` is a budget; the host stops are instantaneous. |

## Limitations

- One foreground and one worker only: the screen shows the two supervisor slots, FG and WK.
- A held app keeps its memory for as long as it stays held; pause trades memory for instant resume.
- Resume works only from the Processes screen. The launcher's A starts a new instance of the package, it does not resume the held one.