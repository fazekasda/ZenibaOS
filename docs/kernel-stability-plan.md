# Kernel stability and performance plan

This plan orders the work on the runtime, the native network service and its MicroPython binding. Stability comes first, then latency, then throughput. It is based on commit `ef4caa1` of 23 December 2026. All paths and line numbers refer to that commit.

No badge was used for this review. Each finding says how it is known:

- **Reproduced.** A host test shows it with the production code.
- **Read.** The code says so, and a second reader confirmed it.
- **Bench.** A hardware report in `docs/evidence` has the number.
- **Inferred.** Likely, still to be measured.

## Verdict

Keep the architecture. One network context on core 0, bounded work per pass, generation-checked handles and a stop-the-world collector are right for two cores and 520 KB of SRAM. The [Pico SDK](https://github.com/raspberrypi/pico-sdk/blob/master/src/rp2_common/pico_cyw43_arch/include/pico/cyw43_arch.h) offers the same polled and background models without an RTOS. The review of the Rust supervisor found no defect in its state machine.

The problems are around that core:

1. Some calls inside the "bounded" pass are not bounded: TLS steps, radio commands, the wait for a lock.
2. Failures are not noticed: a silent radio chip, a full stack, a Rust panic.
3. Memory is in the wrong place. The native image leaves 221,244 bytes of internal SRAM idle while the GC tables, the worker's stack and TLS live in PSRAM.

Moving to FreeRTOS or a second network core is not worth it now. It would add stacks and priority rules, and it would not shorten a TLS step or a radio command.

## Findings

### Stability

| # | Finding | Evidence | Where |
| --- | --- | --- | --- |
| S1 | Core 0's 12 KiB stack overflows when Settings forgets a saved network: at least 13,768 bytes by static count in `tufty2350-netnative`. Nothing reports it. It is harmless today only because the SRAM below the stack is idle. | Read, [stack count](ctf-flash.md#stack) | `znx_wifi_forget_network` |
| S2 | A stopped worker's transfer can stay alive. If the transfer in slot 0 ended first, `znx_xfer_owner_stopped` checks the wrong entry for slot 1. The transfer then starts DNS for an app that is gone and holds its slot until the deadline, up to 600 s. | Reproduced | `firmware/src/net/ffi/xfer.rs:749` |
| S3 | Any app can import `zeniba_netsvc` and call `poll()`, `shutdown()` or `instance_stopped()`, also from core 1. The C state has no lock for that. | Read | `firmware/runtime/zeniba_net_service.c:1134` |
| S4 | The receive table may keep 24 packet buffers, but the native image has 16. Two downloads that nobody reads can use them all. DNS, DHCP and ACKs are then dropped too. | Read; effect inferred | `zeniba_net_service.c:971` |
| S5 | A radio chip that stops answering is never detected. The link stays "up", and each pass can block for up to about 4 s in two radio commands. | Read | `firmware/net/station.c:351` |
| S6 | Starting, stopping or replacing an app can wait up to 3 s without polling the network. | Reproduced | `experiment/launcher/zeniba_shell.py:415`, `:539` |
| S7 | A Rust panic loops forever. A foreground callback that never returns needs the RESET button. | Read | `firmware/src/lib.rs:38` |
| S8 | A worker that ignores its stop keeps the slot until a reset. | Read | `zeniba_relay.c:158` |
| S9 | `quiesce()` reports success when the network shutdown raised. No realistic way for the native shutdown to raise was found. | Reproduced with an injected error | `zeniba_shell.py:1746` |
| S10 | The CTF web server accepts a connection and then closes it when all 5 peers are busy, so its queue never helps. Two phones that load the page together can reach that. | Read; effect inferred | `firmware/runtime/znet_http_server.c:2075`, `:2108` |
| S11 | A closed connection whose peer vanished holds one of 5 TCP slots for lwIP's full retry time. | Read | `firmware/net/tcp_close.c:123` |
| S12 | Pointers to old transfer objects survive a soft reset. Low harm. | Read | `zeniba_net_legacy.c:51` |

### Performance

| # | Finding | Evidence |
| --- | --- | --- |
| P1 | The longest service poll took 534 to 645 ms on V1. A TLS handshake is the likely cause. The native image is unmeasured. | Bench, [session 2](evidence/v1-hw-session-2-report.md); cause inferred |
| P2 | Core 1 spins for the whole TLS step when the worker reads a transfer, because one lock covers the poll pass. | Read, `xfer.rs:795` |
| P3 | Mbed TLS is built without its assembly. The multiply loop runs from flash and uses no `umaal`. | Read in the built image |
| P4 | The heap grows to 8.09 MB before a collection, with 60 KB live afterwards. The collection stops both cores for 26 to 27 ms. No `gc.threshold` is set. | Bench, session 2 |
| P5 | With the link up, each shell pass sends two radio commands, RSSI and BSSID. The RSSI is then thrown away, so the status shows an old value. | Read, `station.c:351`, `zeniba_net_service.c:313` |
| P6 | One transfer moves at most 512 bytes per pass. With 5 ms per pass that is about 100 KB/s. | Inferred |

### Checked and cleared

- **No deadlock between the collector and the transfer lock.** The collector parks the other core by interrupt, which works while that core spins.
- **The radio bus clock is within its limit.** The board sets divider 3, which gives about 42 MHz at 250 MHz.
- **Packet ownership, late TCP callbacks, resolver cancellation and TLS callbacks** are sound.
- **Integer overflow does not panic** in the release build. No panic that a guest can reach was found in the C entry points. The HTTP and WebSocket parsers were not proven and need fuzzing.

## What other systems do

| Practice | Source | Use here |
| --- | --- | --- |
| Keep a native call under about 1 ms | [Erlang NIF guide](https://www.erlang.org/doc/apps/erts/erl_nif.html) | The aim for each step of a pass. TLS needs an exception with its own limit. |
| Continue a public-key operation in slices | [Mbed TLS `ecp.h`](https://github.com/Mbed-TLS/mbedtls/blob/mbedtls-3.6.6/include/mbedtls/ecp.h); Zephyr's TLS sockets [handle that result](https://github.com/zephyrproject-rtos/zephyr/blob/main/subsys/net/lib/sockets/sockets_tls.c) | K12. It covers TLS 1.2 with ECDHE-ECDSA, not RSA certificates. |
| Merge events into a ready state | [CircuitPython](https://github.com/adafruit/circuitpython/blob/main/supervisor/shared/background_callback.c); MicroPython's `schedule()` [fails when its queue is full](https://docs.micropython.org/en/latest/library/micropython.html) | `zeniba_net_ops` already does this. Keep it. |
| Close an app's sockets from a native owner table | [CircuitPython socketpool](https://github.com/adafruit/circuitpython/blob/main/ports/espressif/common-hal/socketpool/Socket.c) | Already the design. S2 is a bug in it. |
| Give each loop its own watchdog channel | [Zephyr task watchdog](https://docs.zephyrproject.org/latest/services/task_wdt/index.html), [ESP-IDF](https://github.com/espressif/esp-idf/blob/master/docs/en/api-reference/system/wdts.rst) | K17 |
| Read into the caller's buffer, never show native memory | [MicroPython speed guide](https://docs.micropython.org/en/latest/reference/speed_python.html) | Keep `readinto`. No zero-copy views, because reuse would invalidate them. |

Published times for Mbed TLS with assembly on a Cortex-M33 at 250 MHz are [83 ms for a P-256 verify and 54 ms for an ECDH operation](https://www.wolfssl.com/wordpress/wp-content/uploads/2026/07/wolfSSL-vs-MbedTLS.docx.pdf). The source is a competitor of Mbed TLS. P-384 needs about 2.8 times the operations, so one verify could take about 240 ms. The bench certificate chain uses P-256 and P-384. Assembly alone will therefore not bring a pass under 100 ms.

## Targets

These are proposals. K01 measures the present values first.

| Measure | Known now | Target |
| --- | --- | --- |
| Longest service pass, TLS included | 534 to 645 ms (V1) | 100 ms, the threshold for an investigation in [network-design.md](network-design.md#qualification) |
| Longest wait of a worker in `readinto` | Not measured, up to one pass | 5 ms |
| Longest collection | 27 ms | 10 ms |
| Free core 0 stack on the deepest path | Below zero | 3,072 bytes, and a fault instead of a silent overflow |
| Radio commands with the link up | 2 per pass | 1 per second |
| Recovery from a silent radio | Never | Link reported down within 10 s, then a rejoin without a reboot |
| Handles, transfers and packet buffers after a stop | Can leak | Back to the baseline |

## Work

Each row is one pull request with its own review unless the order below says otherwise. Sizes: S is up to about 100 changed lines, M up to 400, L more.

### Phase 0: measure and make room

| Task | Size | Work | Done when |
| --- | --- | --- | --- |
| K01 | M | Add counters to `_zeniba.stats()`: longest pass, TLS step, radio command, lock wait and shell loop gap; peak and failures of the packet pools; stack peak of both cores. Record a baseline for V1, native and CTF. | The bench log shows all of them for the same workload. |
| K02 | S | Make flash room. The native image has 2,144 bytes above its 320 KiB floor. Remove the frozen bench modules `zeniba_experiment`, `zeniba_p05` and `zeniba_p08*`, about 24 KB by symbol size, after checking that no shipped path imports them. Also settle `tufty2350-netnative-full`, whose check fails on `main` by 920 bytes against its pinned size. | Image audit passes with at least 16 KB of margin. |

### Phase 1: correctness

| Task | Size | Fixes | Work | Test |
| --- | --- | --- | --- | --- |
| K03 | M | S1 | Finish the open branch `ctf/CTF21-stack` and use it for the native image too: move the Wi-Fi records out of the stack frames, enlarge the stack, set the stack limit register so an overflow faults. | The audit limits frame sizes. On the badge, forget one and all networks and read `stack_peak`. |
| K04 | S | S2, S12 | Select transfers by ID, not by counting calls. Clear the object roots in `znlg_reset()`. | Open two, close the first, stop the owner: none held. Roots are null after a reset without help from the test. |
| K05 | S | S3 | Every entry point raises unless it runs on core 0 outside an app. Check whether the trust anchor read needs the files lock, since core 1 may import from FAT at the same time. | An app and a worker call each entry and get `RuntimeError`. The shell still works. |
| K06 | M | S4, S11 | Size the pool as the CTF image does: limit + 2 per TCP slot + 2, which is 36 buffers and 17,840 bytes more SRAM. Limit out-of-order segments. Abort closed connections after a deadline. | Real lwIP on the host: with two unread streams and small segments a DNS reply still arrives. |
| K07 | S | P5 | Read RSSI once a second and BSSID when the link comes up. Update the published RSSI. | A fake driver counts commands over 1,000 passes. A changed RSSI reaches the status. |
| K08 | M | S5 | After 3 failed commands in a row, which take up to 6 s: report the link as failed, close connections, power-cycle the chip, rejoin with the normal backoff. A wrong key or missing network never triggers it. | A fake driver stays silent until the power cycle. Repeat 50 times on the badge with an injected failure. |
| K09 | S | S6, S9 | Use one tick helper for `step`, `pump` and `register`. `quiesce()` returns False when the shutdown raised, and a second shutdown can finish it. | The reproducer, as a test: poll gap stays below 50 ms during a 3 s wait. |
| K10 | S | S10 | Accept a connection only when a peer slot is free. Give queued connections a deadline. | Seven clients with slow replies all get 200. |
| K11 | S | S7 | On a Rust panic, store a record and reboot through the watchdog. Show it at the next boot. | A test image with an injected panic reboots and reports. |

### Phase 2: latency

| Task | Size | Fixes | Work | Accept or drop |
| --- | --- | --- | --- | --- |
| K12a | S | P3 | Define `MBEDTLS_HAVE_ASM`. | `mbedtls_mpi_core_mla` uses `umaal`, TLS tests pass, handshake time drops. |
| K12b | M | P1, P2 | Take the transfer out of the table, release the lock, run TLS, put it back after checking its ID and cancellation. Run one `mbedtls_ssl_handshake_step` per pass. | A worker read returns within 5 ms during a handshake. Close and owner stop during a handshake are tested. |
| K12c | M | P1 | Enable restartable ECC and treat "crypto in progress" as "call again". The operation limit is global, so check Python's own `ssl` on core 1. | Only if a pass is still above 100 ms after K12a and K12b. |
| K13 | S | P4 | Set `gc.threshold`. Compare 256 KB, 512 KB and 1 MB. | Longest pause at most 10 ms, total GC time not higher than now. |
| K14 | S | P6 | Read several chunks per pass within a time budget, starting at 2 ms. Take turns between transfers. | Throughput rises and the longest pass without TLS does not exceed the budget by more than one chunk. |

### Phase 3: memory placement

This phase depends on K03. Until the stack faults on overflow, the idle SRAM below it hides the damage. Using that SRAM earlier would turn a harmless overflow into corruption.

| Candidate | SRAM | Expected gain | Decide by |
| --- | ---: | --- | --- |
| Larger packet pool (K06) | 17,840 B | No starvation | Needed |
| Worker stack | 16,384 B | Faster calls on core 1, less contention for the shared cache | Worker benchmark |
| TLS records and big-number buffers | about 40 KB | No collection caused by a handshake, fewer PSRAM accesses | K01 handshake time |
| GC tables | about 127 KB | Shorter mark, sweep and allocation | Only if K13 misses its target |

Together with a larger core 0 stack these would use nearly all of the 221,244 bytes. **K15** (L) moves them one at a time, each with a measurement, and stops when the targets are met. The fallback without PSRAM must stay defined: the SRAM is then the Python heap.

### Phase 4: recover from bad apps

| Task | Size | Fixes | Work |
| --- | --- | --- | --- |
| K16 | M | S7, S8 | Holding HOME interrupts a stuck foreground app: first a `KeyboardInterrupt`, then a [VM abort](https://github.com/micropython/micropython/blob/v1.29.0/py/scheduler.c) followed by a soft reset. The abort works on core 0 only. For a worker, retry the pending exception, then offer a VM restart. Never reset core 1 alone while it may hold a lock. |
| K17 | M | S7 | A heartbeat watchdog fed only when the shell loop and the radio service both advance. Its timeout must be longer than any legal wait. It must work together with `machine.WDT`, the shutdown cover and the REPL. Start it after K08 and K12, because they shorten the legal waits. |

### Phase 5: qualify

Run the ten-minute load of [network-design.md](network-design.md#qualification): echo traffic, 2 KiB bursts, a stalled receiver, a fifth connection, and 100 connect and close cycles. Add two HTTPS downloads, app switches, forced collections, HOME presses, 50 radio failures, and 30 soft resets between 4 and 8 s after boot. The station report records 5 failures in 6 such resets on V1 ([report](evidence/station-rc1-h01-report.md)), and their cause is still open. Fuzz the HTTP and WebSocket parsers on the host.

## Order and dependencies

| Task | Starts after |
| --- | --- |
| K01, K02, K04, K05, K07, K09, K10, K11, K16 | Nothing |
| K03 | Nothing. Its merge may need the flash that K02 frees. |
| K06 | K04, K05 and K07, because it changes the same files |
| K08 | K07 |
| K12a, K13, K14 | K01, which gives the baseline |
| K12b, then K12c | K12a |
| K15 | K03 and the results of K12 and K13 |
| K17 | K08 and K12b |

K04, K05 and K07 touch the network service, so they share one pull request with one commit each.

## Decisions

The maintainer decided on 23 December 2026:

1. **Station release candidate.** K03 to K07 go into the candidate. The frozen image `cd5d47c3` has S1 to S5 and has not run on a badge, so the H01 run was still ahead. S5 stays open until K08, which is not in the candidate. When all five have merged, freeze the image again and run H01 once. **Done on 28 December 2026:** the new freeze is `2976126d`. It has K03 to K07, and also K08, which had merged by then. What this point says about K08 was about the candidate as planned on 23 December. H01 is still open ([network plan](network-implementation-plan.md#rc1--verify-and-freeze-the-image)).
2. **40C3.** The CTF image gets K10 and K03 first. K05, K11 and K13 follow only if they are ready before its bench run. TLS work does not matter for a plain HTTP hotspot.
3. **Frozen bench modules.** K02 removes them from the native image. Bench procedures that use them need V1 or a copy on the volume.

V1 stays as it is. It is the rollback image and its digest is pinned.

## Not worth doing now

- **A larger TCP window or MSS.** The 512-byte step and TLS limit the speed first. Measure again after K14.
- **Smaller TLS input records.** Servers may send 16 KB records, and connections would fail.
- **The RP2350 SHA-256 unit for TLS.** TLS copies hash states, and the hardware cannot restore one.
- **TLS on core 1.** The worker's Python already runs there.
- **Another garbage collector or MicroPython's split heap.** The runtime supports one heap area by design.

## Limits of this review

Stack sums, blocking times and the effect of S4 and S10 come from reading code. The GC and poll figures come from V1, not from the native image. The mDNS, WebSocket and captive portal code was not reviewed.
