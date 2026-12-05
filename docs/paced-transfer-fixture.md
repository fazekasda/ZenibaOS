# Paced HTTPS transfer fixture

The [prototype plan](prototype-plan.md#plan) needs a download that is still in flight while the foreground app changes. This fixture (task P06 in the [V1 plan](v1-implementation-plan.md#1-reference-build-and-lifecycle-experiment)) is a small HTTPS server for that test. It sends a body of known size and SHA-256 digest, stops after the first chunk for a configurable pause, and counts requests per request ID. A worker that retries its download shows up as a second request with the same ID.

The code lives in [`tools/paced-fixture/`](../tools/paced-fixture). It uses the Python standard library and the `openssl` command, both in the development shell. It runs on the host. Nothing here runs on the badge yet; P07 adds the device client.

## Commands

Run everything inside `nix develop` from the repository root.

```sh
python3 tools/paced-fixture/fixture.py certs --hostname zeniba-fixture.test
python3 tools/paced-fixture/fixture.py serve --log fixture-events.jsonl
python3 tools/paced-fixture/fixture.py fetch --hostname zeniba-fixture.test --connect 127.0.0.1 --id run-001
python3 tools/paced-fixture/fixture.py manifest --size 65536
python3 tools/paced-fixture/fixture.py rtc --lead 2
```

`certs` writes test keys and certificates to the state directory. `serve` listens on port 8443 on all interfaces and prints one JSON event per line. `fetch` downloads with certificate verification, hashes the body as it arrives and compares it with the manifest. `rtc` prints a MicroPython snippet that sets the badge clock (see [Setting the Tufty RTC](#setting-the-tufty-rtc)).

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

Out-of-range values get HTTP 400 and are not counted. With the defaults a transfer takes about 6.3 seconds: 5 seconds of pause plus 63 chunks at 20 ms.

The body is a concatenation of 32-byte blocks, where block *i* is `SHA-256("zenibaos-paced-v1:" + seed + ":" + i)` with *i* as an 8-byte big-endian integer, cut to `size`. The content is deterministic and incompressible, and does not repeat in any way a buffering bug could hide. For the defaults the digest is `ac209b592a5202a8b8c5127367ac3d97113ffea1ec9b60202f27d51e5038862f`. `fixture.py manifest` prints it for any size and seed.

## Event log

Each line on stdout, and in the `--log` file if given, is a JSON object with `t_ms` (milliseconds on the server's monotonic clock since start) and `event`:

| Event | Fields | Meaning |
| --- | --- | --- |
| `listening` | `bind`, `port`, `variant` | Server ready. |
| `request` | `request_id`, `count`, `repeat`, `peer`, parameters | A `/paced` request arrived. `count` includes this one. |
| `repeat_detected` | `request_id`, `count`, `peer` | The ID had been seen before. |
| `first_chunk` | `request_id`, `bytes` | First chunk written. |
| `pause` | `request_id`, `ms` | Server starts the pause. |
| `complete` | `request_id`, `bytes`, `sha256`, `duration_ms` | All bytes written. |
| `aborted` | `request_id`, `bytes`, `error` | Client went away before the end. |
| `tls_error` | `peer`, `error` | Handshake failed, for example because the client rejected the certificate. |
| `stopped` | `counts` | Server shut down on SIGINT or SIGTERM. |

For the P08 lifecycle gate, the passing server log for one run has exactly one `request` for the run's ID, no `repeat_detected`, and a `complete` whose `sha256` matches the worker's digest. `fetch` exits with status 3 when the server reports a repeat and 1 on a digest or size mismatch.

The log records the peer IP address and nothing else about the client. It contains no keys or Wi-Fi details.

## Test trust provisioning

`certs` creates a private test CA and three server certificates, all ECDSA P-256 with SHA-256:

| Variant | Signed by | Names | Use |
| --- | --- | --- | --- |
| `good` | test CA | `--hostname` and `--ip` values | Normal transfers. |
| `wrong-host` | test CA | `wrong-host.invalid` | Hostname check must fail. |
| `untrusted` | a second CA that is not distributed | `--hostname` and `--ip` values | Chain check must fail. |

Choose the variant with `serve --variant`. P07 uses `wrong-host` and `untrusted` for its bad-certificate cases. The server allows TLS 1.2 and 1.3.

The default state directory is `$XDG_STATE_HOME/zenibaos/paced-fixture`, or `~/.local/state/zenibaos/paced-fixture`. `certs` refuses any directory inside a Git checkout, creates it with mode 0700 and writes keys with mode 0600. The second CA's private key is deleted after signing. `certs.json` in the state directory records the names, validity and the CA's SHA-256 fingerprint.

`certs` writes exactly these entries: `ca.key`, `ca.crt`, `ca.der`, `rogue-ca.crt`, `good.key`, `good.crt`, `wrong-host.key`, `wrong-host.crt`, `untrusted.key`, `untrusted.crt` and `certs.json`. Before it changes anything, it checks each name without following symlinks:

- Without `--force`, any existing entry stops the run, including a dangling symlink, and the message lists what it found.
- With `--force`, a regular file or a symlink (dangling or not) is replaced. A symlink's target is never opened or written.
- A directory, FIFO, socket or device at one of the names stops the run even with `--force`. Remove it by hand.

The tool creates the whole set, `certs.json` included, in a private staging directory inside the state directory, then repeats the check. With `--force` it renames each file over its name. Without it, each file is hard-linked into place, which fails if anything took the name in the meantime; the entries already linked are then removed again. An `openssl` failure leaves the previous set untouched. `certs.json` is published last, so its presence means the other files are in place. A failure during a `--force` publish can still leave old and new files mixed; run `certs --force` again.

To give the badge the trust anchor, copy `ca.der` (DER) or `ca.crt` (PEM) from the state directory. Only these public files leave the host. P07 decides where the device reads its trust roots from and in which format. Check the copy against `ca_sha256` in `certs.json`:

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

## Setting the Tufty RTC

Certificate checks compare the certificate's validity window against the badge's clock. Tufty keeps time in a PCF85063A at I2C address 0x51 on I2C0 (GPIO4 SDA, GPIO5 SCL). GPIO41 `POWER_EN` must be high before the RTC answers ([hardware study](hardware.md#power-and-sleep)). Set the clock to UTC, because certificate times are UTC.

`certs` backdates `notBefore` by one hour, so a clock up to an hour slow still validates a fresh certificate. An unset clock fails validation, which is the case P07 tests.

Until ZenibaOS provides an RTC interface (P02) and a settings screen (U03), set the clock from a MicroPython REPL on a firmware that exposes `machine.I2C`, such as the stock Tufty 3.1.1 image or the P01 reference build:

```sh
python3 tools/paced-fixture/fixture.py rtc --lead 5
```

This prints a snippet with the current UTC time plus five seconds of lead, so there is time to paste it:

```python
# Sets the Tufty PCF85063A to 2026-12-05T13:07:09Z (UTC).
from machine import I2C, Pin
Pin(41, Pin.OUT, value=1)  # POWER_EN feeds the I2C devices
i2c = I2C(0, sda=Pin(4), scl=Pin(5), freq=400_000)
i2c.writeto_mem(0x51, 0x04, bytes([0x09, 0x07, 0x13, 0x05, 0x06, 0x12, 0x26]))
print(i2c.readfrom_mem(0x51, 0x04, 7))
```

The seven bytes fill registers 0x04 to 0x0A: seconds, minutes, hours, day, weekday (0 is Sunday), month and year since 2000. All except the weekday are BCD. Writing the seconds register clears bit 7, the oscillator-stop flag. If that bit reads back as 1 later, the clock lost power and its time is not trustworthy; treat it as unset. `--at 2026-12-05T13:07:09Z` sets a fixed time instead.

This snippet has not been run on a retail badge. The register layout comes from the PCF85063A datasheet and the pins from the [hardware study](hardware.md). Record the first on-device run as P02 hardware evidence. Whether the stock image's own RTC code later overwrites the chip is also unchecked.

## Keeping secrets out of the repository

- Keys stay in the state directory outside the checkout. The tool refuses a state directory inside one.
- Only `ca.der` and `ca.crt` go to the badge. They are public.
- Wi-Fi credentials are not part of this fixture. When sharing a server log or a `fetch` result as evidence, check it for local hostnames or addresses you do not want published.
