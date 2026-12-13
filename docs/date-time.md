# Date and time (SET09B)

SET09B adds the Date & time page to Settings. The wearer sets the clock by hand in local time, chooses a UTC offset and a 12h or 24h clock, and can ask a time server once with Sync now. Auto sync makes small daily corrections and is off until the wearer turns it on. Apps get the local time through a read-only object. The code is [`zeniba_time_page.py`](../experiment/setup/zeniba_time_page.py), frozen into the U03 image and the V1 candidate, with the time helpers and the editor in [`zeniba_prefs.py`](../experiment/setup/zeniba_prefs.py).

No badge has run this. Every statement comes from the host fixtures and the image audits, and [what still needs a badge](#what-still-needs-a-badge) lists the rest.

## The clock stays UTC

The PCF85063A, the RP2350 always-on timer that `time.time()` and TLS read, and the network service all keep UTC, as before. The offset changes what the page, the editor and apps show, never what the RTC holds. A wrong offset therefore cannot make a certificate pass or fail.

## The page

Settings lists it at order 40, where U03's Set clock was. `zeniba_prefs` adds the old UTC-only Set clock row only when the image has no `zeniba_time_page` or the page failed to attach, so the clock can always be set.

| Row | Shows | A |
| --- | --- | --- |
| Set manually | The local time | Opens the six-field editor in local time |
| UTC offset | `+00:00` | Starts choosing: UP and DOWN move 15 minutes, A saves, B or C cancels |
| Clock format | `24h` or `12h` | Switches and saves |
| Sync now | | Asks the time server once ([Sync now](#sync-now)) |
| Auto sync | On or Off | Switches and saves ([auto sync](#auto-sync)) |

The status line shows the local date and weekday, or `Clock not set`, and the offset. UP and DOWN move, C goes back to Settings and HOME to the launcher. The page reads the RTC once a second while it shows and redraws when the minute changes. Each save is one write and a choice that is already saved writes nothing, as on the other pages.

### Set manually

This is U03's editor ([settings notes](settings-files.md#set-clock-in-settings)) with the page's offset. It opens on the local time, or on 2026-01-01 00:00:00 when the RTC is not set. A on the seconds turns the local fields into UTC and sets the RTC. A date the month does not have, and a local time whose UTC lies before 2000 or after 2099, never reach `rtc_set()`. B on the year goes back to the page. It needs no network. A successful set counts as the wearer confirming the clock ([auto sync](#auto-sync)).

### UTC offset

From -12:00 to +14:00 in steps of 15 minutes, 0 by default. UP past +14:00 goes to -12:00 and DOWN past -12:00 to +14:00. Nothing is written until A. There are no time zone rules or daylight saving: the wearer changes the offset when the local clock changes.

## Sync now

A on Sync now starts one SNTP query to `pool.ntp.org` with `Service.query_time()` from [SET09A](network-time.md), on the Wi-Fi link that is up. Sync now never turns Wi-Fi on. Without a link the page says `Not connected to Wi-Fi.` and asks nothing. Within 15 s of the last query it says how many seconds to wait. The query runs on the shell's loop and the screen never blocks.

The answer screen shows the network's time in local time, the clock's time and the change between them. A clock that is not set, or a change over 120 s, is marked `Large change` in amber. The last line says `Not verified` and names the network and the reply's round trip: anyone on the path can answer an SNTP query ([network time](network-time.md#using-the-result)).

Nothing is written before A. A takes `utc()` at that moment, sets the RTC and reads it back. The set is refused when:

- the answer is more than 60 s old (`utc()` is `None`): the screen says so, and A asks again;
- the Wi-Fi link went down, or changed network, at any time since the query started;
- the RTC does not read back within 2 s of what was set, or `rtc_set()` failed.

B or C goes back to the page and HOME to the launcher. Leaving the screen, including for one the shell opens, cancels a running query and drops an answer. A failure shows its cause (`no link`, `DNS failed`, `no reply`, `bad reply`, `I/O error`), and A asks again once the 15 s are over. A refusal by the server (kiss of death) also turns auto sync off. A successful set confirms the clock.

## Auto sync

Off by default. When on, it asks at most once a day and only when all of this holds:

- the wearer has confirmed the clock since the counter started: a set by hand or an accepted Sync now;
- the RTC is set;
- the link is up on the saved, selected network: never during or after a trial join, and never on another network;
- no HTTPS transfer is running and the 15 s since the last query are over;
- 24 hours have passed since the last automatic query, both by the RTC (kept in the file, so a reboot does not ask again) and by the boot's monotonic clock.

It looks at most every 5 s. A query that is started counts, whatever its result, so a failure waits a day too: there is no retry. Auto sync never turns Wi-Fi on, wakes the panel, or starts anything during Sleep, when the network service does not exist.

The answer is written without asking only if:

- the reply's round trip was at most 1,000 ms;
- the correction is at most 120 s;
- the corrections it made since the wearer last confirmed, added up as absolute values, stay at most 300 s;
- the link did not go down or change network during the query;
- no transfer started during the query.

Otherwise nothing is written, and the Auto sync row's detail line says why, for example `Auto sync: +3h00m off. Use Sync now.` The write takes `utc()` at that moment and reads the RTC back. A write the RTC does not keep counts nothing. A refusal by the server turns auto sync off and saves that. Turning auto sync off cancels a running query.

## What apps see

The page puts a `LocalTime` into the foreground's module cache as `zeniba_time` and posts `EV_LOCALTIME` (`0x4210`) to that generation, from the shell's step hook. It does so once per foreground generation, so a relaunch or the wake from Sleep gets one too, and again after every change of the offset or the format. The foreground may be running or held behind Settings. The [author guide](author-guide.md#local-time-zeniba_time) lists the calls.

`LocalTime` holds a copy of the two values and the conversion. It has no reference to the settings file or the RTC, so an app can change only its own copy. As with `zeniba_net`, this is a cooperative interface, not an isolation boundary: the guest runs in the same VM. The worker does not get it. The reference clock shows UTC and the word `UTC` until the object arrives, so it works in an image without the page.

## The settings

The `time` section of `/zeniba/device.json` ([preference file](display-settings.md#the-preference-file)), in the same 2,048-byte file and version 1:

```json
{"v": 1, "time": {"off": 0, "h24": true, "auto": false, "conf": 0, "sum": 0, "last": 0}}
```

| Field | Values | Default |
| --- | --- | --- |
| `off` | Minutes, -720 to 840, a multiple of 15 | 0 |
| `h24` | `true`, `false` | `true` |
| `auto` | `true`, `false` | `false` |
| `conf` | Seconds since 2000-01-01 UTC when the wearer last set or accepted the clock, 0 for never | 0 |
| `sum` | Seconds auto sync moved the clock since then, added up as absolute values | 0 |
| `last` | Seconds since 2000-01-01 UTC of the last automatic query, 0 for never | 0 |

A field that is not valid reads as its default. The section takes about 100 bytes.

### For later tasks (SET10)

| Call | Effect |
| --- | --- |
| `zeniba_time_page.reset(sh)` | Removes the `time` section: offset 0, 24h, auto sync off, no confirmation. Cancels a running query. The RTC keeps its time |

It raises `OSError` or `ValueError` like `zeniba_device.Section.reset()`, with the file unchanged.

## Host tests

`nix build .#checks.x86_64-linux.setup-host-tests` runs [`timepage.py`](../experiment/setup/test/timepage.py) and its mutants after the Power fixture, on the U03 image's modules and the real `apps/clock/main.py`. The network time is a scripted stand-in for SET09A's `TimeQuery` on the shell's real network service, so the link, trial joins and transfers are the real `zeniba_wifi` ones. No packet leaves the process.

- page: order 40 in place of Set clock, the defaults, nothing written on opening, bad stored values, Set clock in an image without the page
- offset and format: 15 minute steps, both ends and the wrap, saved on A only, 12h and 24h
- editor: local to UTC, the day, month and year rolling over both ways at -12:00, -3:00, +0:45, +5:30 and +14:00, leap days, a UTC result outside 2000-2099, invalid dates, an unset RTC offline
- clock app: local time and the offset, an app changing its copy, a new copy after a change, the redraw on `EV_LOCALTIME`, 12h, rollover in four directions, UTC without the page, an unset RTC
- Sync now: offline, one query and the answer as a claim, nothing before A, `utc()` at A, unset and large changes, B, HOME and leaving cancel, the 15 s wait, an old answer, a changed link, an RTC that does not keep the time, a refusing server
- auto: off by default, no query before a confirmation, a day's correction counted up to 300 s, no second query within 24 h or after a reboot, over 120 s, a slow reply, an RTC write that fails, an unset RTC, a trial join, a transfer before and during the query, a link change, a failure not retried, a refusal turning it off, turning it off during a query
- `reset()`

| Mutant | Must fail |
| --- | --- |
| the Date & time row is not registered | Date & time is page 40 |
| Set clock stays beside Date & time | Set clock is gone |
| no Set clock row without the page | without the page Set clock comes back |
| a bad stored offset is kept | offset -735 reads as 0 |
| the offset moves in 30 minute steps | 15 min steps |
| the offset does not wrap at -12:00 | -12:00 wraps to +14:00 |
| the offset is saved while choosing | nothing written while choosing |
| 12h by default | 24h by default |
| the editor ignores the offset when it sets | local 03:04:05 at +01:00 sets 02:04:05 UTC |
| local to UTC adds the offset | local 03:04:05 at +01:00 sets 02:04:05 UTC |
| the editor opens on UTC | it opens on the local time |
| leap years are ignored | sets 2028-02-29 01:30:00 |
| a converted time outside 2000-2099 is not checked | before 2000 in UTC is refused |
| a manual set does not confirm the clock | the wearer's set confirms the clock |
| B on the year goes to the menu | B on the year goes back to Date & time |
| the foreground is not handed zeniba_time | the clock shows local time 17:30 |
| no EV_LOCALTIME after the hand-over | a new hand-over redraws the clock within a pass |
| a new offset does not reach the app | a new offset reaches the clock at once |
| the app shares the settings instead of a copy | the copy has no way to write settings |
| the clock app ignores zeniba_time | the clock shows local time 17:30 |
| the clock app crashes before it is handed zeniba_time | the clock shows local time 17:30 |
| the clock app has no 12h format | 12h: the clock draws 5:15 PM |
| the clock app does not redraw on EV_LOCALTIME | a new hand-over redraws the clock within a pass |
| Sync now asks without a link | offline Sync now asks nothing |
| Sync now sets the answer without A | nothing written before A |
| Sync now writes the time of the reply | A writes the time at the moment of A |
| leaving Sync now keeps the query | B cancels the query |
| the 15 s between queries is not shown | within 15 s it says Wait 15 s |
| an answer is applied after the link changed | a link change: not set |
| the RTC is not read back | an RTC that does not keep the time is reported |
| a refusing server leaves auto sync on | auto off after the server refuses |
| auto sync on by default | auto sync is off by default: no query |
| auto sync without the wearer's confirmation | no query until the wearer confirms |
| auto sync asks again within a day | no second query within 24 h |
| the last query is not kept over a reboot | after a reboot within 24 h no query |
| auto sync during a trial join | no query during a trial join |
| auto sync starts during a transfer | no query while a transfer runs |
| auto sync writes during a transfer | a transfer that started during the query: not applied |
| no limit on one automatic correction | a 121 s correction waits for the wearer |
| no limit on the corrections added up | corrections past 300 s in total wait for the wearer |
| a slow reply is applied | a slow reply is not applied |
| an automatic answer is applied after the link changed | a link change during the query: not applied |
| a failed automatic query is retried | a failure is not retried within the day |
| turning auto sync off leaves its query running | turning auto off cancels it |
| an automatic write that fails counts as done | an automatic write the RTC does not keep counts nothing |
| reset() keeps the time section | reset() removes the time section |

[`candidate.py`](../experiment/candidate/test/candidate.py) installs the real clock beside every extension and checks local time in 12h format across midnight, and again after Sleep, with a new foreground generation. Its mutant makes the hand-over ignore the generation. [`console.py`](../experiment/candidate/test/console.py) checks the new screens and the local clock faces for overlap, edges, contrast and glyphs, with one mutant that drops the amber of a large change, and `nix build .#ui-preview` draws them.

### Results

From a run on the build host, 13 December 2026, on `v1/SET09B-clock` from `main` at `6237248`. `nix build` and `nix flake check` passed.

```text
setup-host-tests, timepage: 146 checks, mutants: 46 passed of 46
setup-host-tests, setup, display, keyboard, power: unchanged and passing (23, 38, 26, 32 mutants)
candidate-host-tests:       135 checks, mutants: 22 passed of 22
console:                    367 checks, mutants: 27 passed of 27
refapps-host-tests:         101 checks, mutants: 26 passed of 26
```

| Image | Audit | Firmware partition use | Change from U01 | Static SRAM | UF2 SHA-256 |
| --- | --- | --- | --- | --- | --- |
| U03 settings | 29 checks, ok | 1,631,292 B | +38,952 B | unchanged | `3ee626d6349345a085ee513a0d0834d6e9a8d1e9203a362c169ce2a1dd0871b9` |
| V1 candidate | 49 checks, ok | 1,636,224 B | +43,884 B | unchanged | `09cf94d9fa923b20b2b0f99024377a2138c65353605210c4c3713bc9d5e91662` |

The page adds 10,188 B to U03 and 10,172 B to the candidate ([size budget](size-budget.md)). The audits were not relaxed: no function changed size or was added, the candidate's growth is the sum of the task images', and the clock's pinned digest is now `864b73ff46dcbc98c56ce2b0b8a05a9154012730b5ed51545343383cf6bcef20`. The refapps mutant that removes the clock's `EV_RESUMED` redraw was updated to the new line.

## What still needs a badge

| Question | Status |
| --- | --- |
| Sync now against `pool.ntp.org` over CYW43, with the clock set and unset, and the round trip shown | Not run; the query is SET09A's, also untested on hardware |
| Auto sync over a day on a real network, with the minutely worker fetching | Not run |
| `rtc_set()` and the read back on the PCF85063A and the always-on timer after a sync, and a TLS transfer right after | Not run |
| The local time surviving a reset, and the offset applied at the first frame after boot | Not run |
| The new screens and the 12h clock face legible on the panel | Not run; `ui-preview` only |
| A badge that loses power during the save after a sync | Not run; the preference file's power cuts are simulated in SET01 |
