# V1 hardware session 2 (10 and 11 December 2026)

The second retail run of the [V1 hardware validation plan](../v1-hardware-validation.md), on images with the fixes HF1 to HF9 ([hardware fixes](../v1-hardware-fixes.md)). It covers the phases H0 and H2 to H8. The ten-hour run H9 is put off by the maintainer, and H10, the restore to stock, follows when no more runs are planned. The step-by-step record, with every check, value and earlier attempt, is in [the session report](v1-hw-session-2-report.md). The serial log, photos, video, correlator output and the small logs attached to some steps stay in the session directory outside the repository. Figures that come from them and not from the report say so or name HF10's trial runs.

| Item | Value |
| --- | --- |
| Board | The badge of session 1: retail Tufty 2350, USB serial `49a88fae7ca2f00b` |
| Candidate | `tufty2350-v1-candidate`, UF2 sha256 `b07fa13c…ed8526`, built from `281a457` (PR #35) |
| P08 image | `e7004cc1…a7df37`, same commit |
| Board test image | `cb838904…05c807`. It did not change with HF7 to HF9, so phase H2 was run once, on 10 December |
| Bench | Linux host, 2.4 GHz hotspot, the paced HTTPS fixture, inline USB meter, webcam on the badge. The LiPo was out except in H8.05 |
| Result | H2 to H8: every step passes except H7.06 (HF11). H2.06 was skipped for H7.01, and H7.01 is open |

Two kinds of runs do not count here and are named because they led to the fixes.

**Earlier rounds of the recorded steps.** P08 ran on images with fewer fixes until it passed. The first attempt stopped at HF5 and the second at HF6, each in a session directory of its own. The third ran H3 completely on an image with HF1 to HF6, and its correlation failed for HF7. That round is in the report as the earlier attempts of H3. After HF9 the whole of H3 ran again on the final P08 image.

**Trial runs overnight**, unattended, on the candidate `6107cc7b…` with HF1 to HF7, to try the steps of H4 to H7 that need no operator. They are not in the report:

| Steps | Outcome |
| --- | --- |
| H4.01, H4.07, H5.01, H5.03, H6.01, H6.10, H6.11, H6.14, H7.07, H7.08 | Passed, with figures close to the recorded ones |
| H6.09 | Two passes after nine failed attempts. The bench started the saves before the transfer ran, and its first corrections were not enough |
| H6.13 | Refused: the private directory of the trial had no backup of the drive |
| The IPC run of H6.12, with the HOME press made at the pin | Found HF8 and HF9 |
| Power per Wi-Fi mode and brightness, and one hour each awake, with the screen off and asleep | The tables of HF10 |

Every step from H4 on was recorded for the first time on the final candidate.

In the report seven steps have an earlier attempt marked failed that passes now:

| Step | Failed attempts | Cause |
| --- | --- | --- |
| H0.02 | 2 | The board test audit still asked for a symbol that HF6 had removed |
| H3.06 | 3 | Operator timing: the first two records are of one run with presses too early and too late, in the third the cue for A was too short to hear |
| H3.07 | 2 | The clock had lost its time with the power |
| H3.08 | 2 | A fixture record was missing, then HF7 |
| H5.09 | 1 | The console dropped the failure line before the host had opened the port |
| H6.03 | 1 | The agent started the run before the maintainer was ready |
| H6.07 | 1 | The clock was set without the reset the [lifecycle gate](../lifecycle-gate.md) asks for |

## Findings

| Finding | Where | State |
| --- | --- | --- |
| [HF5](../v1-hardware-fixes.md#hf5--button-edges-survive-a-soft-reset): button edges are off after a MicroPython soft reset | P08 image | Fixed, re-checked in H3.10 and H3.11 |
| [HF6](../v1-hardware-fixes.md#hf6--the-backlight-survives-a-soft-reset): the backlight stops at a soft reset | P08 image | Fixed, re-checked in H3.11 |
| [HF7](../v1-hardware-fixes.md#hf7--the-wi-fi-join-time-is-measured): the join time is always 0 or -1 ms | First four P08 runs | Fixed. The eight runs report 2.8 to 2.9 s on a warm radio and 8.5 to 8.7 s after a power cut |
| [HF8](../v1-hardware-fixes.md#hf8--an-app-without-on_event-survives-its-first-event): an app without `on_event` is stopped by its first event | `ipcsrv` on the candidate | Fixed, re-checked in H6.12 |
| [HF9](../v1-hardware-fixes.md#hf9--refusals-by-service-name-are-counted): `MISSING` refusals by name are not counted | H6.12 | Fixed, 4 refusals counted as 4 |
| [HF10](../v1-hardware-fixes.md#hf10--ten-hours-on-the-battery-need-less-power): the badge draws 153 mA with one update a minute, where ten hours allow 85 | H7.05 | Open, put aside by the maintainer |
| [HF11](../v1-hardware-fixes.md#hf11--wi-fi-comes-back-after-an-outage): Wi-Fi never comes back after an outage | H7.06 | Open |
| [HF12](../v1-hardware-fixes.md#hf12--small-things-on-the-launchers-screens): small things on the launcher's screens | H4.02, H5.07, H8.04 | Open |
| [HF13](../v1-hardware-fixes.md#hf13--the-home-hook-keeps-its-budget): the Home hook takes 139 to 151 ms against a budget of 20 ms | H5.05, H7.07 | Open |

The four fixes from session 1 hold on the badge: no lost tap (HF1), both clocks set and the worker's fetches accepted after a hard reset (HF2), status 0 from `https://example.com/`, which answers in chunks (HF3), and no solid block for any punctuation in the launcher or recovery (HF4).

## P08 on both images

Eight runs, each with 55 of 55 checks on the badge and `CORRELATE PASS` against the fixture's log.

| Image | Runs | `gap_active_us_max` | `callback0` / `callback1` max | Longest collection stop | `join_ms` |
| --- | --- | --- | --- | --- | --- |
| P08 image, three soft runs | `p82df4f451`, `p875dace9a`, `p80d5c45a9` | 120 to 124 ms | 1.50 s / 481 to 577 ms | 26.3 ms | 2,845 to 2,886 |
| P08 image, cold run | `p8ca71eedd` | 119 ms | 1.50 s / 481 ms | 26.3 ms | 8,660 |
| Candidate, three soft runs | `p876ace602`, `p89e166e0a`, `p851217802` | 119 to 149 ms | 1.50 s / 382 to 476 ms | 26.6 ms | 2,834 to 2,882 |
| Candidate, cold run | `p81f94de7e` | 120 ms | 1.50 s / 476 ms | 26.7 ms | 8,545 |

The 1.50 s callback is the one the gate runs on purpose to hold HOME back. The radio's `gap_us_max` contains it and is 1.58 to 1.59 s in all eight runs. The board's own `poll_gap_us_max` also counts the idle time before a run, up to 39 minutes, so it says nothing about the gate.

Memory. The SRAM arena counts from power-on, so only the cold runs give it clean; it is the same in the soft runs. The other peaks start anew in each run, and the table has the highest of the four:

| | P08 image | Candidate |
| --- | --- | --- |
| Static SRAM | 222,172 B | 229,964 B |
| SRAM arena peak | 2,820 B | 3,220 B |
| PSRAM heap peak of 8,259,072 B | 8,093,920 B | 8,131,136 B |
| Stack peak, core 0 / core 1 | 4,864 / 2,016 B | 4,840 / 2,088 B |

The heap peak is garbage the gate makes on purpose. After a collection 60 KB stay in use on the P08 image and 66 to 77 KB on the candidate.

## The wearer workflow

All steps of H5 pass on the candidate: install over USB, eject, choose the defaults, boot into them, fetch, HOME, stop the worker, delete its package, boot without it, break the clock with a half copy, return to the launcher with the reason, recovery with C held, repair over USB, and Set clock. The worker started its first two fetches 2 s and 66 s after the boot. Both were finished when the bench looked, and the second one's status, the only one the worker keeps, was 0. Session 1 failed here.

## Measurements

| Quantity | Result | Step |
| --- | --- | --- |
| Button service, board test image | 72 presses, 32 of them during a transfer, 0 lost; latency 2,000 / 2,004 / 2,257 µs min / median / max; frame 7,389 to 7,661 µs; 0 TE timeouts | H2.05 |
| DOWN in the launcher to its frame sent | 200 presses made at the pin, 0 lost; 21 / 22 / 68 ms min / median / max. The finger and the panel are not in it | H7.09 |
| HOME to the launcher's frame sent | 304 / 305 / 306 ms with 20 packages installed. The Home hook takes 139 to 151 ms of that over 21 presses, against a budget of 20 ms, almost all of it `gc.collect()`; the package scan takes 111 ms. The package count, the hook and the scan are from the serial log | H7.07, H5.05 |
| Wake from Sleep to the clock started | 241 ms | H7.04 |
| Flash stall during 50 saves under load | 58.7 ms at most. 3 of 53 windows proven to overlap the transfer, `CORRELATE RESULT PASS`; the longest save took 2.7 s for 160 KiB | H6.09 |
| Settings save | 8.6 ms median, 133 ms at most, over 1,100 saves | H8.01 |
| IPC | `PEER_GONE` for each of four parked requests, `MISSING` after it, answers after a restart. Five events were queued while HOME held the client; at most four of them are endings, as it keeps four requests out. At least four endings arrived after the resume | H6.12 |
| Package scan | 36 / 224 / 498 ms for 5 / 30 / 64 packages; 448 / 8,992 / 22,048 B of heap held | H6.14 |
| App held for ten minutes | Heap in use 70,752 B at the start and 74,272 B at the end, 77,408 B at most. The 3.5 KB come with the first minute; after that the samples stay at 74.2 KB but for one (from the step's log). At most 1 event queued | H7.08 |
| Requests in an hour | 59 started and 59 finished in 60.8 min, gaps 60 to 65 s, never under a minute. The last one's status is 0; the worker does not keep the others' | H7.02 |
| Fetches with the screen off | 2 started and finished in 140 s | H7.03 |
| Current at 5.1 V from USB | 153 mA with the clock in front, 86 mA with the screen off, 48 mA asleep | H7.05 |
| RTC on the LiPo alone | Offset against the host 0.193 s before and 0.199 s after 128 s without USB, from the step's log | H8.05 |

The 48 mA asleep is with both apps stopped, Wi-Fi off and the panel dark. The processor and the PSRAM keep running.

## Robustness

| What | Result | Step |
| --- | --- | --- |
| Power cut during settings saves | 10 of 10: the selection is the last one saved, or the one being saved (one cut). The LiPo was out, and the serial log has a new boot after each cut | H8.01 |
| USB pulled in the middle of a copy | The drive mounts, the 13 complete files are intact, the unfinished package is refused with its reason and the clock runs. A new copy repairs it | H8.02 |
| `mkfs.fat -S 4096` from the host | The volume mounts with `apps/` and `assets/` created again, and the selection is kept | H8.03 |
| `CLOCK` and `Café` written by Linux | `CLOCK` starts as the saved `clock`. `Café` is listed with the request to rename it | H8.04 |
| USB out for 32 s, the LiPo unplugged in that time | The RTC reports the time as unset and the clock says `CLOCK NOT SET`. Its registers were 5 s behind, so the time itself had nearly survived; the firmware is right not to trust it. The 32 s and the 5 s come from the log attached to H8.05 | H8.05 |
| Four malformed `wifi.json` files | The reason is logged, Wi-Fi stays off, the apps start, and Files, Processes, Boot apps, Set clock and recovery open. HOME closes the first four, as the log attached to H8.06 shows | H8.06 |
| Hotspot off for 60 and 81 s | **Fails**, HF11 | H7.06 |

## Still open

- **HF10 to HF13**, which the maintainer wants fixed in a later change, then H7.06 and P08 again on the rebuilt images.
- **Button-to-pixel with the finger and the panel** (H7.01). The maintainer filmed presses at 240 fps, but the thumb rested on the button, so the moment of contact cannot be seen. H7.09 measures the rest of the way.
- **The ten-hour run** (H9), put off with HF10.
- **The restore** (H10).
