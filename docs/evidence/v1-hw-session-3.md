# V1 hardware session 3 (13 December 2026)

We repeated the [hardware validation](../v1-hardware-validation.md) on the retail Tufty 2350 from session 2. The [generated report](v1-hw-session-3-report.md) retains earlier attempts. Raw serial logs, fixture traces and photographs stay outside the repository.

The first pair was built from `3c80530`. The later candidate includes the USB console fix from `9aabf25`. The generated reports list the bench commits that pinned those images. The second report flags a dirty checkout because the first report and this write-up were untracked when the recheck began. H0.01 verified each UF2 against its pin.

| Image | UF2 SHA-256 |
| --- | --- |
| Candidate before HF15 | `316c8dbded73c383d4c804100c5f8bd7bba6a70f05500ecd0f30d7ae0b7e68a1` |
| P08 before HF15 | `6c6cc65d87e225192a57c1bbc4a6683dca3104785355a04d5e10e101ee477509` |
| Board test | `caf8a363af134cf0b43e30bf13d8e27f918b111bf93aa0705562adc57fde864f` |

## H5 · Boot apps and recovery

On candidate `316c8dbd`, 13 of 14 steps passed. H5.03 failed twice. The USB console joined two lines at `worker MinuZenibaOS: foreground clock launched as instance 1`. The two apps ran, but the trace could not establish the required launch order. H5.08 passed despite losing the beginning of its boot log.

| Step | Observation |
| --- | --- |
| H5.04 | The clock advanced and showed the date. Six worker fetches returned status 0. |
| H5.05 | HOME opened the launcher with clock held and minutely running. The serial log had no slow-hook warning. The earlier session 3a image logged 136 ms. |
| H5.07 | Files stayed selected after the operator deleted minutely. |
| H5.09–13 | A partial copy broke clock. The launcher reported the failure, C opened recovery, and a USB repair restored the advancing clock. |
| H5.14 | The operator set the time manually through Settings → Date & time → Set manually. |

## P08 · Lifecycle checks

All four P08 image runs passed 55/55 and each returned `CORRELATE PASS` in H3.08.

The first candidate cold attempt, `p873b4206b`, scored 54/55. The callback ended at 64,310,563 µs. HOME registered at 64,330,807 µs, 20.244 ms outside the required window. HOME still preempted the queue. We kept the failed attempt and disconnected USB for 18 seconds with the LiPo out before retrying.

H6.08 returned `CORRELATE PASS` for all four candidate captures. The following eight captures each passed 55/55. The final column measures the longest interval between application service polls during an active transfer. The CYW43 driver's internal servicing interval remains unmeasured.

| Image | Run | Capture | Active gap (µs) |
| --- | --- | --- | ---: |
| P08 | 1 | `p820886e08` | 94,149 |
| P08 | 2 | `p884cedde8` | 92,909 |
| P08 | 3 | `p896a021db` | 93,489 |
| P08 | Cold | `p84fa28c26` | 94,214 |
| Candidate | 1 | `p8e0dd262a` | 94,848 |
| Candidate | 2 | `p840d496b9` | 94,660 |
| Candidate | 3 | `p84c94bc5f` | 90,891 |
| Candidate | Cold | `p84bdc85f4` | 105,725 |

The longest candidate callbacks took 1,500,570 µs on core 0 (deliberately held) and 302,107 µs on core 1. The largest sampled GC heap use on the candidate was 6,274,816 B in run 3.

| Cold capture | P08 | Candidate |
| --- | ---: | ---: |
| `power_on_run` | 1 | 2 |
| Static SRAM (B) | 222,876 | 230,668 |
| Peak live malloc (B) | 1,100 | 1,100 |
| Arena peak since power-on (B) | 2,116 | 2,516 |
| Stack watermarks, cores 0 / 1 (B) | 4,808 / 2,016 | 4,840 / 2,024 |
| Sampled GC heap peak (B) | 6,092,192 | 6,250,880 |

The candidate cold run followed a power cut, a host clock set and a C-held reset. Its arena peak includes recovery startup. H6.10 verified restoration of the candidate's private volume. H6.13 installed both packages. Because we skipped H6.12, the saved selection still had clock alone.

## HF15 · USB boot log

The [recheck report](v1-hw-session-3-hf15-report.md) covers a separate flash of candidate `26ea7b5e77d4c20dcb8dffdab852c3295ed2c8f5e2f370c77fdfe04f9a7e041a` from `9aabf25` (PR #61). H0.01 verified the image digests and H0.02 recorded the audits. The bench flashed through `machine.bootloader()` with the saved volume in place. The P08 runs above predate this change. We limited the repeat to the affected boot checks.

- H5.08 booted clock alone. H5.09 recreated the partial copy and H5.12 repaired it over USB.
- H6.13 reinstalled the packages and launched clock. H5.02 saved the pair.
- H5.03 passed after a reset through the REPL. Lines 20, 22, 23 and 24 showed the saved pair, minutely spawning, clock launching and the Wi-Fi join starting, in order.

## HF11 · Wi-Fi recovery

H7.06 passed on the HF15 candidate. Each run saw the link leave `up` and return within 100 seconds of hotspot restoration. A new request started after the link came back and finished with status 0 within 150 seconds. The timing excludes requests already in progress at rejoin.

| Case | Measured hotspot outage | Link up after return | Successful fetch after return |
| --- | ---: | ---: | ---: |
| 60 s outage | 60.4 s | 3.7 s | 63.5 s |
| 180 s outage | 180.5 s | 5.7 s | 8.5 s |
| Start offline, restore 80 s after shell startup | 82.3 s | 41.6 s | 45.6 s |

The offline case includes the soft reset in the measured outage. These checks cover an awake badge and startup. Sleep and wake follow a separate path.

## HF10 and HF14 · Power with the clock in front

The inline USB meter measured the badge with the LiPo out, clock in front, minutely selected and the default display level of 128. These readings come from webcam photographs of the meter.

| Candidate | Elapsed | Meter increment | Average | Approximate current at 5.12 V |
| --- | ---: | ---: | ---: | ---: |
| `cc2897c4…`, session 3a | 610 s | 86 mWh | 0.508 W | 99 mA |
| `26ea7b5e…`, after HF13–15 | 611 s | 33,192 to 33,282 mWh (+90 mWh) | 0.530 W | 103 mA |

The second interval showed no saving. Several changes separate the builds, so the 4 mWh difference cannot be attributed to heap sampling alone. This was an awake-state comparison. It does not measure battery life or repeat the full H7.05 matrix. H9 remains open.

## HOME and held memory

On the HF15 candidate, H7.07 issued ten HOME presses in software. The median time to draw the launcher was 123.5 ms. Time to send its frame was 124.4 ms minimum, 124.8 ms median and 164.7 ms maximum. The hook produced no slow warning. The 20 ms budget applies to the hook alone. These frame times exclude physical contact and panel response.

H7.08 held clock for ten minutes and resumed it. Across eleven held samples, the median allocated heap rose from 119,296 B in the first three to 119,328 B in the last three. The 32 B increase was below the 16 KiB limit. At most one event was queued.

H7.09 drove 200 DOWN presses at the pin. All 200 moved the selection once. The sent-frame times were 30.2 ms minimum, 34.4 ms median, 35.9 ms at the 95th percentile and 36.1 ms maximum.

H7.01 and further power tests (H7.02–05 and H9) were deferred by the maintainer. The awake meter comparison above is the only new power measurement.

## HF12 · Launcher and recovery

On `316c8dbd…`, H4.02 showed “Boot apps and preferences erased. Apps kept.” after the third B press. H5.07 left Files selected after deleting minutely.

On `26ea7b5e…`, H8.04 used Linux to rename the clock folder to `CLOCK` and add a test folder named `Café`. The saved lowercase selection launched the uppercase folder. The console decoded the final byte (0x82) as é. The webcam showed `Caf?` with one question mark, and A returned “Rename this folder”. After removing the test copy and restoring `clock`, both saved apps started again.
