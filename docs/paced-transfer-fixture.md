# Paced HTTPS transfer fixture

The [prototype plan](prototype-plan.md#plan) needs a download that is still in flight while the foreground app changes. This fixture (task P06 in the [V1 plan](v1-implementation-plan.md#1-reference-build-and-lifecycle-experiment)) is a small HTTPS server for that test. It sends a body of known size and SHA-256 digest, stops after the first chunk for a configurable pause, and counts requests per request ID. A worker that retries its download shows up as a second request with the same ID.

The code lives in [`tools/paced-fixture/`](../tools/paced-fixture). It uses the Python standard library and the `openssl` command, both in the development shell. It runs on the host. The badge client is the [network service](network-service.md) from P07.

## Commands

Run everything inside `nix develop` from the repository root.

```sh
python3 tools/paced-fixture/fixture.py certs --hostname zeniba-fixture.test
python3 tools/paced-fixture/fixture.py serve --log fixture-events.jsonl
python3 tools/paced-fixture/fixture.py fetch --hostname zeniba-fixture.test --connect 127.0.0.1 --id run-001
python3 tools/paced-fixture/fixture.py manifest --size 65536
python3 tools/paced-fixture/fixture.py rtc --lead 2
python3 tools/paced-fixture/fixture.py rtc --check
python3 tools/paced-fixture/fixture.py rtc-state 'RTC_STATE {...}'
```

`certs` writes test keys and certificates to the state directory. `serve` listens on port 8443 on all interfaces and prints one JSON event per line. `fetch` downloads with certificate verification, hashes the body as it arrives and compares it with the manifest. `rtc` prints MicroPython that sets both badge clocks and checks them. `rtc --check` prints a read-only snippet that reports them, and `rtc-state` compares that report with the host clock (see [Setting the Tufty clocks](#setting-the-tufty-clocks)).

`tools/paced-fixture/demo.sh` runs the whole sequence on loopback with throwaway certificates, then repeats a request and checks that the server counted it twice. The unit tests run under `nix flake check` as `checks.<system>.paced-fixture`, or directly:

```sh
nix develop -c python3 -m unittest discover -s tools/paced-fixture -v
```

## Server interface

| Request | Response |
| --- | --- |
| `GET /paced/<request-id>` | The body, with `Content-Length`, `X-Zeniba-Request-Id`, `X-Zeniba-Request-Count` and `X-Zeniba-Body-Sha256` headers. The server closes the connection afterwards. |
| `GET /manifest` | JSON with `size`, `seed` and `sha256` for the same query parameters. |
| `GET /requests/<request-id>` | JSON with the number of times the server has seen that ID since it started. |
| `GET /requests` | JSON with every ID and its count. |

A request ID is 1 to 64 characters from `A-Z a-z 0-9 . _ -`. The worker picks the ID and logs it, so the worker's trace and the server's log can be matched. Use a new ID for each intended download. The ID goes in the path, not a header, so it stays visible even if the device client cannot set custom headers.

The `/paced` and `/manifest` endpoints accept these query parameters:

| Parameter | Default | Range | Meaning |
| --- | --- | --- | --- |
| `size` | 65536 | 0 to 16 MiB | Body length in bytes. |
| `seed` | `zenibaos` | `[A-Za-z0-9._-]{1,64}` | Changes the body content and digest. |
| `chunk` | 1024 | 1 to 65536 | Bytes per write. The first chunk is exactly this size unless the body is shorter. |
| `first_pause_ms` | 5000 | 0 to 600000 | Pause after sending the first chunk. |
| `interval_ms` | 20 | 0 to 10000 | Pause between later chunks. |
| `framing` | `length` | `length` or `chunked` | `chunked` sends the same body as HTTP chunks of `chunk` bytes with `Transfer-Encoding: chunked` instead of `Content-Length`; the pause and interval fall between those chunks, and the digest header and manifest are unchanged. `fetch --framing chunked` sends the same parameter. |

Out-of-range values get HTTP 400 and are not counted. With the defaults a transfer takes about 6.3 seconds: 5 seconds of pause plus 63 chunks at 20 ms.

The body is a concatenation of 32-byte blocks, where block *i* is `SHA-256("zenibaos-paced-v1:" + seed + ":" + i)` with *i* as an 8-byte big-endian integer, cut to `size`. The content is deterministic and incompressible, and does not repeat in any way a buffering bug could hide. For the defaults the digest is `ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f`. `fixture.py manifest` prints it for any size and seed.

## Event log

Each line on stdout, and in the `--log` file if given, is a JSON object with `t_ms` (milliseconds on the server's monotonic clock since start), `session` and `event`. `session` is 16 hex digits chosen when `serve` starts. `--log` appends, so one file can hold several server runs, and `t_ms` restarts at 0 in each. Compare times only within one session. Lines of one session are written in time order.

| Event | Fields | Meaning |
| --- | --- | --- |
| `listening` | `bind`, `port`, `variant`, `state_dir`, `generation` | Server ready. `generation` is null for a state directory written by an older version. |
| `request` | `request_id`, `count`, `repeat`, `peer`, parameters | A `/paced` request arrived. `count` includes this one. |
| `repeat_detected` | `request_id`, `count`, `peer` | The ID had been seen before. |
| `first_chunk` | `request_id`, `bytes` | First chunk written. |
| `chunk` | `request_id`, `index`, `offset`, `bytes`, `start_ms` | Only with `serve --log-chunks`. One body chunk was written. `start_ms` is the time just before the write began, so no byte of the chunk left the server earlier; `t_ms` is after the write returned. |
| `pause` | `request_id`, `ms` | Server starts the pause. |
| `complete` | `request_id`, `bytes`, `sha256`, `duration_ms` | All bytes written. |
| `aborted` | `request_id`, `bytes`, `error` | Client went away before the end. |
| `tls_error` | `peer`, `error` | Handshake failed, for example because the client rejected the certificate. |
| `stopped` | `counts` | Server shut down on SIGINT or SIGTERM. |

For the P08 lifecycle gate, the passing server log for one run comes from one session and has, for each of the run's IDs, exactly one `request` with `count` 1, one `first_chunk`, one `pause` and one terminal record, with no `repeat_detected`. Completed transfers end in a `complete` whose `bytes` and `sha256` match the manifest and the worker's digest. The transfer the badge cancels ends in `aborted`. [The lifecycle gate](lifecycle-gate.md#correlating-the-traces) lists every check. `fetch` exits with status 3 when the server reports a repeat and 1 on a digest or size mismatch.

The log records the peer IP address and nothing else about the client. It contains no keys or Wi-Fi details.

## Test trust provisioning

`certs` creates a private test CA and three server certificates, all ECDSA P-256 with SHA-256:

| Variant | Signed by | Names | Use |
| --- | --- | --- | --- |
| `good` | test CA | `--hostname` and `--ip` values | Normal transfers. |
| `wrong-host` | test CA | `wrong-host.invalid` | Hostname check must fail. |
| `untrusted` | a second CA that is not distributed | `--hostname` and `--ip` values | Chain check must fail. |

Choose the variant with `serve --variant`. P07 uses `wrong-host` and `untrusted` for its bad-certificate cases. The server allows TLS 1.2 and 1.3.

The default state directory is `$XDG_STATE_HOME/zenibaos/paced-fixture`, or `~/.local/state/zenibaos/paced-fixture`. `certs` refuses any directory inside a Git checkout, creates it with mode 0700 and writes keys with mode 0600. The second CA's private key is deleted after signing. `certs.json` records the names, validity, the generation ID and the CA's SHA-256 fingerprint.

Each run writes one complete set into its own generation directory and switches to it with a single rename:

```
state/
  .lock                          exclusive for a running `certs`, shared while `serve` loads its key pair
  current -> generations/<id>
  generations/<id>/              ca.key ca.crt ca.der rogue-ca.crt good.* wrong-host.* untrusted.* certs.json
  ca.crt -> current/ca.crt       one link for each file in the set
```

The published names are `ca.key`, `ca.crt`, `ca.der`, `rogue-ca.crt`, `good.key`, `good.crt`, `wrong-host.key`, `wrong-host.crt`, `untrusted.key`, `untrusted.crt`, `certs.json` and `current`. Before it changes anything, `certs` checks each name without following symlinks:

- Without `--force`, any existing entry stops the run, including a dangling symlink, and the message lists what it found.
- With `--force`, a regular file or a symlink (dangling or not) is replaced by renaming a new symlink over it. An old symlink's target is never opened or written. Plain files left by an earlier version of this tool are replaced the same way.
- A directory, FIFO, socket or device at one of the names stops the run even with `--force`, and so does a `generations` entry that is not a directory. Remove it by hand.

A run takes an exclusive lock on `.lock`, so two `certs` runs on one directory go one after the other. A second `certs --force` publishes its own set after the first. A second run without `--force` finds the first run's set and stops. `serve` takes a shared lock on `.lock` from resolving `current` until it has loaded the key and certificate, including from a flat directory left by an older version. A `certs` run started in that window waits for it, so it cannot switch `current` or migrate the files the server is reading. `serve` releases the lock before it accepts connections, so a running server never blocks `certs`.

The run picks a generation ID that nothing under `generations/` uses yet, builds the set in a new staging directory there, checks the names again and renames the directory to that ID. The rename never replaces an existing entry: if something took the ID while `openssl` ran, even an empty directory, the run stops with exit 1 and that entry stays as it was. That guarantee comes from Linux `renameat2` with `RENAME_NOREPLACE`, and `certs` has no fallback: checking first and then renaming would let another process create an empty directory in between, which a plain rename replaces. If the C library has no `renameat2`, or the filesystem under `--state-dir` rejects the flag, the run stops with exit 1 before publishing, says so, and removes only its own staging directory. `current` and the active set stay as they were. Keep the state directory on a local filesystem such as ext4, xfs, btrfs or tmpfs. It then points each top-level name at `current/<name>` and replaces `current` last. The links resolve through `current`, which still names the old set until that last rename. A stopped or failed run therefore leaves every file a reader can open in the old set. When it stops while replacing plain files from an earlier version of this tool, some names are missing instead. Run `certs --force` again to finish. Without `--force`, each link is created exclusively, which fails if anything took the name in the meantime; the links already created are then removed again. A run that fails before replacing `current` removes the staging or generation directory it created. It unlinks only the file names it writes and then removes the directory with `rmdir`, so a directory that holds anything else stays, with a warning. An `openssl` failure leaves the previous set untouched.

`certs` reports the outcome in its exit status and in the `status` field of the JSON it prints:

| Exit | `status` | Meaning |
| --- | --- | --- |
| 0 | `active` | The new set is active and the state directory was synced. Nothing runs after the sync, so other entries in the state directory, readable or not, cannot change this result. |
| 1 | none, message only | The run stopped before replacing `current`: a refusal, an `openssl` failure, or a staging or publish error, which says "`current` was not changed". Readers still get the previous set, or missing names after an interrupted migration from plain files. |
| 3 | `active-not-durable` | `current` already names the new generation and readers get the new CA, but syncing the state directory failed. After a crash the directory may show the old set, or old and new links side by side. The warning on stderr names the generation. Run `certs --force` again once the disk is healthy. Copy `ca.der` to the badge only after a run that exits 0. |

`certs` deletes no earlier generations. Every set it published stays under `generations/<id>/` in the private state directory, and so do staging directories left by a killed run (`generations/.staging-*`) and temporary links (`.<name>.<hex>.tmp`). It never deletes anything it did not create in the same run. Each generation is 11 small files, so the fixture needs no retention policy. To reclaim space, stop `serve` and delete old `generations/<id>/` directories by hand; keep the one `current` names. `serve` resolves `current` once and loads the key and certificate from that generation, so a concurrent `certs --force` cannot pair a key with another set's certificate. Its `listening` event names the generation it serves. A running server keeps the set it started with; restart it after `certs --force`. To copy several files by hand, take them all from one `generations/<id>/` directory rather than through the top-level links.

To give the badge the trust anchor, copy `ca.der` (DER) or `ca.crt` (PEM) from the state directory. Only these public files leave the host. P07 decides where the device reads its trust roots from and in which format. Check the copy against `ca_sha256` in `certs.json` from the same generation:

```sh
openssl x509 -in ca.der -inform DER -outform DER | sha256sum
```

Do not add the test CA to the host's or a browser's trust store. Its key can sign a certificate for any name. Certificates are valid for 30 days by default (`--days`). Regenerate with `certs --force` and copy the new `ca.der` to the badge afterwards.

### Reaching the server from the badge

The badge validates the hostname, so it must reach the server by a name listed in the `good` certificate. `.test` is a reserved top-level domain and never resolves on the public internet. Pick one of these:

- Add a local DNS entry on the test network that maps `zeniba-fixture.test` to the host's LAN address. Most routers and dnsmasq support a static host entry.
- Generate the certificate for a name that already resolves on the network, for example `certs --hostname mybox.lan --force`.

An `--ip` entry adds an IP address SAN, which works for host-side testing. Whether the device TLS stack matches an IP SAN is untested; prefer a DNS name, which also exercises DNS as P07 requires.

The host firewall must allow inbound TCP on the chosen port (8443 by default).

## Setting the Tufty clocks

Certificate checks compare the certificate's validity window against the badge's clock. Tufty has two clocks, and the TLS stack reads only one of them. Set both to UTC, because certificate times are UTC.

| Clock | Read by | Survives a reset | Time source |
| --- | --- | --- | --- |
| RP2350 always-on timer (`machine.RTC`) | mbedTLS, `time.time()`, `time.localtime()` | No. `main.c` restarts it at 2021-01-01 on every hard reset and wake from off. | 1 kHz tick derived from the RP2350 crystal oscillator (`aon_timer_start` selects XOSC) |
| PCF85063A at I2C 0x51 on I2C0 (GPIO4 SDA, GPIO5 SCL) | stock `badgeware.rtc`, alarms and wake | Yes, while the battery holds | its own 32.768 kHz crystal |

GPIO41 `POWER_EN` must be high before the PCF85063A answers ([hardware study](hardware.md#power-and-sleep)).

### What the stock 3.1.1 image does

These findings come from the sources at the commits Tufty 3.1.1 builds from: [pimoroni/tufty2350 v3.1.1](https://github.com/pimoroni/tufty2350/tree/v3.1.1) (`ee84772`), [pimoroni/micropython `bw-1.29.0-gc`](https://github.com/pimoroni/micropython/tree/41d1e00) (`41d1e00`), [pimoroni-pico `f5ad524`](https://github.com/pimoroni/pimoroni-pico/tree/f5ad5244cff915d69cacd006fd3ccd71935b591e) for the PCF85063A driver, and the pico-sdk submodule `98a542c`.

- **mbedTLS reads the always-on timer.** `ports/rp2/mbedtls/mbedtls_config_port.h` sets `MBEDTLS_PLATFORM_TIME_MACRO` to `rp2_rtctime_seconds`, which returns `aon_timer_get_time()`. A PCF85063A that holds the right time does not help TLS until something copies it across.
- **Boot copies one clock into the other.** `boot.py` imports `badgeware`, which runs `modules/common/badgeware/rtc.py`. If the always-on year is 2025 or later, it writes that time into the PCF85063A. Otherwise, if the PCF85063A year is 2025 or later, it copies the PCF85063A into the always-on timer. After a hard reset the always-on timer reads 2021, so the PCF85063A wins. After a soft reset (Ctrl-D) the always-on timer keeps running and overwrites the PCF85063A. Setting only one clock is therefore undone or ignored, depending on the reset.
- **Tuple order and weekday differ between interfaces.**
  - `machine.RTC().datetime()` uses `(year, month, day, weekday, hour, minute, second, subsecond)`. It returns weekday Monday = 0 and ignores the weekday on write, computing it from the date.
  - `pcf85063a.PCF85063A.datetime()` uses `(year, month, day, hour, minute, second, weekday)` with Monday = 0. The driver stores the weekday register as Sunday = 0. It converts with `(weekday + 1) % 7` on write and `(register + 6) % 7` on read.
  - The chip itself does not check the weekday. It only increments it at midnight.
- **The stock Clock app writes local time.** Its NTP sync (button B, or automatically when the year reads 2021 or earlier) passes the result through its daylight-saving table and writes local time into both clocks. TLS then runs off by the configured UTC offset. After using the Clock app, run the snippet below again. `badgeware.rtc.time_from_ntp()`, used by the ISS tracker, stays in UTC.
- **Neither clock's drift has been measured.** The always-on timer runs at the RP2350 crystal's accuracy, but every hard reset and wake from off discards its time. The PCF85063A's accuracy depends on its crystal and the offset register, which stock code never sets. A crystal that is off by 20 ppm drifts 1.7 s a day.

### Setting both clocks

Until ZenibaOS provides an RTC interface (P02) and a settings screen (U03), set the clocks from a MicroPython REPL on a firmware that exposes `machine.I2C` and `machine.RTC`, such as the stock Tufty 3.1.1 image or the P01 reference build:

```sh
python3 tools/paced-fixture/fixture.py rtc --lead 5
```

This prints a snippet for the current UTC time plus five seconds of lead, giving you time to paste it. The snippet defines functions, so enter it in paste mode: press Ctrl-E, paste, then press Ctrl-D. `--at 2026-12-05T13:07:09Z` sets a fixed time instead. The snippet:

1. Raises GPIO41 and opens I2C0 at 400 kHz.
2. Reads PCF85063A control register 0x00 and stops without writing if the STOP bit (0x20) or 12-hour mode (0x02) is set.
3. Sets `machine.RTC` with weekday Monday = 0, for example `RTC().datetime((2026, 12, 5, 5, 13, 7, 9, 0))`.
4. Writes PCF85063A registers 0x04 to 0x0A, for example `bytes([0x09, 0x07, 0x13, 0x05, 0x06, 0x12, 0x26])`. The bytes hold seconds, minutes, hours, day, weekday (0 is Sunday), month and year since 2000. All except the weekday are BCD. Writing the seconds register clears bit 7, the oscillator-stop flag.
5. Reads both clocks back. Each must be 0 to 2 s past the target, the two must agree within 2 s, the oscillator-stop flag must be clear, and both weekdays must match the date. It prints `RTC_OK machine.RTC=... PCF85063A=...` or raises `RuntimeError('RTC_FAIL ...')` naming each mismatch.

The readback cannot tell whether the target itself was right, for example if you pasted the snippet long after printing it. Check that separately against the host.

### Checking the clocks against the host

```sh
python3 tools/paced-fixture/fixture.py rtc --check
```

This prints a read-only snippet. Paste it the same way. It prints one line:

```
RTC_STATE {"machine_rtc": "2026-12-05T13:07:09Z", "pcf85063a": "2026-12-05T13:07:09Z", "skew_s": 0, "os_flag": 0, "control_1": 0}
```

Copy the line to the host straight away and compare it with the host clock:

```sh
python3 tools/paced-fixture/fixture.py rtc-state 'RTC_STATE {...}'
```

The output adds each clock's offset from the host in seconds (positive means the badge is ahead) and `trusted`. `trusted` is true when both clocks are within the one-hour `notBefore` backdate of the host, the oscillator-stop flag is clear, and the chip is running in 24-hour mode. The command exits 1 when `trusted` is false. Copying the line by hand adds a second or two of delay, which is fine for certificate checks but too coarse for a precise drift figure. To estimate drift, run the check twice, a day or more apart, and compare the offsets.

### Host verification and pending device evidence

`tools/paced-fixture/test_rtc.py` runs both snippets under CPython against a simulated badge built from the pinned sources: `machine.RTC` ignores the weekday on write and returns Monday = 0, the PCF85063A is a register file, and the I2C bus answers only when GPIO41 is high. The tests cover:

- a set from the 2021 reset state;
- a rollover across a year boundary between write and readback;
- a lost PCF85063A write, an ignored `machine.RTC` write and a wrong weekday convention, each of which must fail;
- refusal to write a stopped or 12-hour chip;
- the `RTC_STATE` report and its comparison with the host clock;
- the snippet's calendar arithmetic against Python's for 2000 to 2099.

These tests do not replace a badge run. Still pending as P02 hardware evidence on a retail Tufty with stock 3.1.1:

- `RTC_OK` from the set snippet, then `trusted` from `rtc-state`.
- The same after a soft reset (Ctrl-D) and after a hard reset (RESET button), confirming the boot-time copy in both directions.
- An HTTPS fetch against the `good` certificate after a hard reset without re-running the snippet. This shows TLS uses the restored time.
- Offsets measured at least 24 hours apart, with and without USB power, for both clocks.
- Whether the PCF85063A keeps time with the battery disconnected, and whether the oscillator-stop flag reports the loss.

## Keeping secrets out of the repository

- Keys stay in the state directory outside the checkout. The tool refuses a state directory inside one.
- Only `ca.der` and `ca.crt` go to the badge. They are public.
- Wi-Fi credentials are not part of this fixture. When sharing a server log or a `fetch` result as evidence, check it for local hostnames or addresses you do not want published.
