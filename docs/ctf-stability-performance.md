# Stability and performance of the CTF

What was studied on 23 and 24 December 2026 while the full app came back, what was found and what was done about it. Nothing of the new code has run on a badge. "Host" figures come from the pinned unix port and a fake radio. "Badge" figures marked as estimates are the host time multiplied by 150, a factor that nobody has measured.

## Boot freeze

On 23 December the badge showed a black screen and froze when Citizen and the CTF worker started together at boot.

The vendor's port of MicroPython gives the parser one block of SRAM, 80 KiB that the display code also uses, to build its parse trees in. Its own comment says that only one parse at a time may use it. ZenibaOS compiles on both cores. When the foreground app and the worker are loaded at the same moment, each parse starts at the beginning of the same block and overwrites the tree of the other. The compiler then follows a damaged tree and jumps to a random address.

| Emulator run with the badge's own files | Result |
| --- | --- |
| Memory without delays | Both apps start. The worker is compiled before the shell loads Citizen. |
| PSRAM with a delay, three values, the image of that day and main | Core 1 jumps to a wrong address in the compiler each time. Once Citizen failed too, with a `NameError`. |
| The same without the CTF | Citizen starts |
| The same with both apps and without the shared block | Both apps start |
| The finished image (UF2 `7ba66aff…`, with CTF26, CTF16 and CTF28) on the same files, PSRAM with the middle delay of 20, 24 December | Both apps start. No error in 16 simulated seconds, and Citizen draws its screen. |
| The smoke check `tufty2350-sim-smoke-ctf` ([tools/sim](../tools/sim/README.md#the-ctf-image), task CTF32): the files of `ctf-drive`, PSRAM delay 20, 24 December | Both apps start, Citizen and CTF Controls show the worker's answers. With the shared block put back (`ctf-test-parse-arena`), Citizen and the worker both fail to start with an exception. |

The emulator does not model the timing of the PSRAM exactly, so the delay is a guess. The run of the finished image used the older apps that were on the badge's drive. A boot on the badge has to confirm the fix. V1 loads apps on both cores in the same way and had the same block. Its image was changed later (24 December, [HF16](v1-hardware-fixes.md#hf16--an-app-and-a-worker-can-load-at-the-same-time)): V1 files up to `e14e78a3…` still have the fault.

Task CTF30 removed the shared block from the native images, and HF16 moved that change into V1, on which they are built. Loading an app now takes its parse trees from the Python heap in PSRAM, which is slower. Nobody has measured by how much.

The other state that both cores use while they load apps was checked, too. The table of interned strings and the garbage collector have locks, and each app has its own list of modules. One gap was left in the build for 40C3 (UF2 `42460fca…`): the file systems have no lock of their own. The loader and the network service share one, but the shell's own reads and writes on core 0 do not take it, so they can run while a worker loads its files on core 1.

In the emulator, HOME during the load made the worker fail in some runs. This was the CTF build for 40C3 (UF2 `42460fca…`) with Citizen and the CTF worker in the boot slots:

| Run | Worker failed |
| --- | --- |
| HOME during the load, PSRAM delay 20 | 3 of 59 |
| HOME during the load, PSRAM delay 22 | 0 of 26 |
| HOME during the load, PSRAM delay 40 | 6 of 22, five of them probably the same case |
| No HOME, or HOME once the worker runs | 0 of 6 |

- The errors were an `OSError` at line 13 and an exception at line 336 or 46. Once an `AttributeError` came after the worker had reported itself as loaded, so a load can end with wrong contents.
- Citizen never failed. The public volume was byte for byte the same after every run.
- B on CTF Controls started the worker again after each kind of failure, one run each.
- The missing lock is the cause ([file access from two cores](file-access.md)). It can also corrupt memory. `tufty2350-netnative` has the lock since 26 December and `tufty2350-ctf` since 31 December 2026. The steps to see it are in the [emulator README](../tools/sim/README.md#home-while-a-worker-loads).
- A deletion or a Wi-Fi save during the load was not tested. No badge was tried.

On 31 December 2026 the image with the lock (UF2 `94d08e39…`) was run in the emulator with HOME at 17 moments of the load: nine at a delay of 20, from 4.0 to 6.4 s after `worker CTF Controls spawned`, and eight at 40, from 5.0 to 9.8 s. The worker loaded and got its store each time. **This does not show that the lock helped:** the build for 40C3 also passed the three moments that were tried beside it. The runs that show the effect of the lock are those of the [native image](file-access.md#before-and-after). No check presses HOME during the load on the CTF image, and no badge has run it. So [wait for the worker](ctf-event-hour.md#after-every-reset) to answer before you start a game.

## Plain file names

This section is about the CTF build for 40C3 (UF2 `42460fca…`). For a plain name such as `notes.txt` on a littlefs volume, MicroPython there builds the path in one buffer that both cores share. Two calls at the same moment can overwrite each other's path. A full path such as `/notes.txt` avoids this buffer. **It does not replace the missing lock** described [above](#boot-freeze): file use on both cores at once is unsafe in that build.

This comes from a review of the source and a test on a unix build with a littlefs volume at `/`. That test had the new file system lock, which the build for 40C3 does not have. Even with the lock, plain names went wrong: `two.txt` then held the data of `one.txt`, and no call reported an error. The full-path run showed no mix-up. Full paths without the lock were not tested. Nothing of this was shown on a badge or on the CTF image. `tufty2350-ctf` has the lock and the fix for plain names since 31 December 2026 ([above the lock](file-access.md#above-the-lock)). Full paths are still the rule, because both cores share one current directory.

## Hotspot start

The hotspot has failed on the badge with "the radio did not keep the rates". The driver sets the allowed rates with ioctl 72 and reads them back with ioctl 71.

- On a related chip (CYW55913, [WHD issue 23](https://github.com/Infineon/wifi-host-driver/issues/23)), setting 72 changes what ioctl 114 returns and not what 71 returns. If the CYW43439 does the same, the check fails with correct rates. This is not proven for our chip.
- The check asked for an exact list, which is stricter than the venue rules. It also came first and so hid the results of every later setting.
- Nothing was checked again after the hotspot was up.

Task CTF26 reads the rates in use, tries again within the venue rules, checks again once the hotspot is up and logs every setting over USB. A start that fails still leaves the radio without power.

The badge cannot measure the rate of its beacons or its real transmit power. Both need separate equipment before the hotspot is used at the venue.

The emulator cannot test the hotspot start. Its model of the radio chip orders the bytes on the bus in another way than the driver, so the start ends with `access point: the start failed at the driver (-3)`. In a trial on 24 December the model was corrected as far as the start needs. Two things showed:

- The start reached the check of the settings. The model has no access point mode, so the check failed, as it should. It read every setting for the log within a few milliseconds.
- The log then stopped in the middle of its first line, and the badge no longer answered. This is a fault of the model and not of the firmware. The chip asks for attention on the data line while a packet waits, and the model holds that line high whenever the bus is idle. Core 0 took 7.6 million interrupts in the run, almost all of its time, and never got to send the log or to cut the radio's power.

So the lines for a refused setting have not been seen on a console yet. The first failed start on a badge will show them. The log of a usual failed start fits in the 2 KiB buffer of the USB console. If the radio also refuses many of the reads, it can be longer. The log stops asking the radio after 3 seconds.

Not tried, for a later test on the badge if connections drop: minimum power consumption (`mpc`) 0, power save off, and ARP and neighbour offload off.

## Web server

| Finding | Effect | Task |
| --- | --- | --- |
| Memory runs out while the worker takes in a batch of requests | The rest of the batch is lost. The clients stay connected without an answer and hold 1 of 5 places each. Reproduced on the host with an injected error. | CTF27 |
| A request arrives while all five are in use, some by clients that have gone | It is dropped and its connection stays open. Found by reading. | CTF27 |
| The store takes more than 10 seconds | The answer is ready, but the connection is closed. Found by reading. | CTF27 |
| The app never answers a request | The HTTP server had no deadline for this and did not notice that the client had gone. Found by reading. It now closes such a request after 45 seconds. The longest wait that the app can cause is about 25 seconds, calculated from the code. | CTF28 |
| A worker that sends datagrams without a pause | The first version of the UDP code could keep the network core busy without an end. Found in review, before it was merged. One pass now sends at most four. | CTF16 |
| A phone leaves in the middle of a reply | Its place is held for up to 15 seconds. Accepted. | none |
| The worker dies | Nothing starts it again, and the hotspot ends with it. No input that does this was found. 400,000 random JSON texts raised only `ValueError`. | none |

## Loading the page

The page was 5 files with 54,599 bytes when this was studied. With the live rounds it is about 62 KB, so the times below grow by about an eighth. The worker sends 1 KiB at a time to each connection and waits for a timer in between, so the timer decides how long the page takes. The model below leaves out the radio and assumes 5 ms for a pass of the shell.

| Change | One phone | Two phones | Decision |
| --- | --- | --- | --- |
| 20 ms timer, as it was | 425 ms | 625 ms | |
| 5 ms timer | 225 ms | 340 ms | Done in CTF27 |
| gzip with the 20 ms timer | 155 ms | 230 ms | Open. It needs a build step, and `curl` then needs `--compressed`. |
| Minified and gzip | 130 ms | 175 ms | Open. The page tests would have to run on the result. |
| One JavaScript bundle | 940 ms | 945 ms | No. It loses the parallel connections. |
| Keep connections alive | not modelled | not modelled | No. An idle phone would hold 1 of the places for up to 15 seconds. |

gzip also cuts the time on the air to about a third, which matters more at a crowded venue than these figures show. It is the next step if the page is slow on real phones.

## Worker, memory and flash

| What | Host | Badge |
| --- | --- | --- |
| Facts of the worst Cache Me Maybe round (seed 2340477782) | 1.4 ms, 361 KB of garbage | about 200 ms, estimate |
| Facts of a typical round | 25 to 53 µs | 4 to 8 ms, estimate |
| Leaderboard with 64 players | 83 µs | about 12 ms, estimate |
| Page files in memory | 54.6 KB | 0.7% of the heap |
| Garbage collection | | 26 to 27 ms, both cores, [measured on V1](kernel-stability-plan.md) |
| An award | 0 to 2 erases | a few ms to about 120 ms in separate stops, estimate |
| Saving the settings | 7 erases | about 0.4 s, estimate, and only while no game runs |

The live rounds, measured on 24 December on the 64-bit unix port with a fake radio and store. The bytes are all that was allocated, garbage included:

| What | Host, median | Allocated | Badge, estimate |
| --- | --- | --- | --- |
| Make a Partial Delivery round | 74 µs | 8,192 bytes | 11 ms |
| Make a Relay Desk round | 78 µs | 12,288 bytes | 12 ms |
| Make a Split Jurisdiction round | 62 µs | 6,400 bytes | 9 ms |
| One `AGAIN` datagram and its reply | 38 µs | 2,240 bytes | 6 ms |
| One DNS question and its reply | 62 µs | 9,344 bytes | 9 ms |

With two players who each play all six rounds, the worker kept at most 102,656 bytes after a collection, and 132,960 bytes with the garbage of one callback. Pointers on the badge are half as long, so it should need less. A callback takes at most four datagrams, so a flood of DNS questions costs about 40 ms for each turn by this estimate, and the web server gets its turn in between.

The badge screen made the facts of a round up to three times. CTF27 keeps them. Sending the page makes about 2 KB of garbage for a file, so it does not cause collections. Task K13 of the [kernel stability plan](kernel-stability-plan.md) would make collections shorter by starting them earlier. It is still open, because it has to be measured on a badge. Flash wear is negligible for an event.

## Second core's stack

A reply with extra headers (CTF15) uses 1,336 bytes of the stack below the Python call, and 512 before. Python stops its own calls 768 bytes above the end of core 1's stack. The CTF worker calls it from far above that limit. An app that does so at the limit of its recursion could write past the end.

## What only a badge can tell

- Boot with Citizen and the CTF worker in the boot slots, ten times. Step 6 of the [rehearsal](ctf-rehearsal.md) has the details.
- Read `_zeniba.stats()` before and after a run of the [bench test](ctf-bench.md): `max_callback_us`, `gc_max_us`, `gc_stopped_max_us` and `heap_peak_used`.
- Time the round with seed 2340477782 once, which replaces the factor of 150.
- Time each page file with one and with two real phones, both iPhone and Android.
- Watch for stops while Citizen draws and a player gets an award.
- Send DNS questions without a pause from one laptop and load the page on a phone at the same time.
