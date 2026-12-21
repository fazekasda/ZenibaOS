# hwbench: the V1 hardware validation bench

`hwbench` drives the retail runs in [the V1 hardware validation plan](../../docs/v1-hardware-validation.md). It does the host side of each step (flashing, copying apps over USB disk mode, sending REPL commands, capturing the console) and stops to ask the operator for the steps only a person can do: pressing buttons, holding C at reset, reading the screen, plugging the cable.

Python 3 standard library only, so it runs from the bench shell without extra packages:

```sh
nix develop .#bench        # python3, mpremote, picotool, openssl
python3 -m unittest discover -s tools/hwbench -v
```

## Bench camera

The bench shell includes `v4l2-ctl`. On the Logitech HD Pro Webcam C920, `hw photo` sets manual focus 100, exposure 156 (15.6 ms), gain 48 and white balance 5600 K after streaming starts. These values suit the current distance to the badge. Set `HWBENCH_TUNE=0` to leave camera controls alone. Other models use their existing settings.

## Modules

Every module is a flat file in this directory. Tests are `test_<module>.py` next to it and use `unittest` only. No test touches real hardware, the network or files outside a temporary directory.

| Module | Role |
| --- | --- |
| `fakebadge.py` | A MicroPython REPL simulator on a pseudo-terminal, for tests |
| `serialmux.py` | Owns the badge's serial port, logs every byte with timestamps and accepts writes over a Unix socket |
| `repl.py` | Client of `serialmux`: follows the log, waits for text, interrupts and runs code through the raw REPL |
| `logparse.py` | Pure parsers for the lines the images print |
| `devices.py` | Finds the badge's serial port, the `RP2350` boot drive and the public volume, and mounts, copies and ejects |
| `evidence.py` | The session directory: identity, step records and attachments |
| `report.py` | Renders a session as Markdown for an evidence PR |
| `phases.py` | The steps of each phase of the plan |
| `badgecode.py` | The MicroPython snippets the bench runs at the raw REPL (the HF1 tap test, both clocks, IPC, a held foreground, Home timing, the Wi-Fi rejoin watch) and the parsers for what they print |
| `scanbench.py` | Generates trivial packages and times the badge's package scan (H6.14) |
| `runlog.py` | Logs pings to the badge and its DNS queries through a long run and summarises them (H7.02) |
| `cutloop.py` | Saves the boot selection in a loop while the operator cuts the power, and judges what came back (H8.01) |
| `cue.py` | Plays a sound when the P08 run asks the operator for a press, and repeats it until the badge has logged the press (H3, H6) |
| `wsbench.py` | Host-only WebSocket soak for N85: four paced peers, bursts, a stalled reader, a fifth connection and connect cycles against a `ws://` endpoint, with a redacted JSON report |
| `packages/probe/` | A foreground app that shows the minutely worker's latest result, installed on the badge for the bench |
| `packages/ipcsrv/` | A worker serving "weather" over IPC, answering parked requests every 2 s, for the S01 bench |
| `packages/ipcfg/` | A foreground keeping 4 "weather" requests outstanding and printing every ending, for the S01 bench |
| `hwbench.py` | The command line |

## Interfaces

### Serial log format (`serialmux.py` writes, `repl.py` and `logparse.py` read)

The log is JSON Lines, one object per line, appended and flushed per record:

```json
{"t": 1765372800.123456, "m": 5123.456789, "d": "rx", "s": "ZenibaOS: boot selection ...", "p": false}
```

| Key | Meaning |
| --- | --- |
| `t` | Host wall clock, `time.time()`, when the first byte of the record arrived |
| `m` | Host monotonic clock, `time.monotonic()`, at the same instant |
| `d` | `rx` bytes from the badge, `tx` bytes the host sent, `ev` a mux event |
| `s` | Text. `rx` and `tx` are decoded as UTF-8 with `errors="backslashreplace"`. An `rx` record holds one line without its `\n`; a trailing `\r` is removed |
| `p` | `true` when an `rx` record is a partial line: no `\n` arrived within 50 ms of the last byte. The next `rx` record continues the same line. Only `rx` records carry `p` |

`ev` texts: `open <path>`, `close <reason>`, `mark <label>`, `stop`.

### Mux control socket

`serialmux.py` listens on a Unix stream socket. Each request is one JSON object on one line, and the reply is one JSON object on one line:

| Request | Reply |
| --- | --- |
| `{"op": "write", "data": "<base64>"}` | `{"ok": true, "n": <bytes written>}`, or `{"ok": false, "error": "not connected"}`. With `"log": "<text>"` the serial log gets that text instead of the bytes, for a write that carries a secret |
| `{"op": "mark", "label": "<text>"}` | `{"ok": true, "offset": <log size in bytes after the mark record>}` |
| `{"op": "status"}` | `{"ok": true, "connected": <bool>, "path": "<device>", "log": "<log path>", "offset": <log size in bytes>, "rx_bytes": <n>, "tx_bytes": <n>}` |
| `{"op": "stop"}` | `{"ok": true}`, then the mux closes the port and exits |

### Session directory (`evidence.py`)

A session lives outside the repository in a directory of mode 700, given by `HWBENCH_SESSION`. It holds `session.json` (board identity, image digests, repository commit, host), `steps.jsonl` (one record per step), `serial.jsonl` (the mux log), `mux.sock` and `attachments/`. Credentials must never enter it: the Wi-Fi file and keys stay in the bench's private directory described in the plan. `$BENCH/redact.txt` lists them, one per line. Records and attachments that contain one are refused, printed commands and their errors show `[redacted]`, code that carries one is logged as `[code withheld]`, and `report` searches every file of the session and stops if it finds one. The commands that run or record steps refuse to start without `BENCH`.

## Running a session

The commands below run from the repository root inside `nix develop .#bench`. `BENCH` is the private directory (mode 700) that holds the Wi-Fi key, the provisioning files and the badge backups; `HWBENCH_SESSION` is a new, empty session directory.

```sh
umask 077
export BENCH=~/.local/state/zeniba-bench/private
export HWBENCH_SESSION=~/.local/state/zeniba-bench/session-2
hw() { python3 tools/hwbench/hwbench.py "$@"; }

hw init --note "what this session is for" --serial 49a88fae7ca2f00b   # --serial when H1 does not run
hw mux start              # pairs every image's port by the serial number, in either case
hw list H5                # the steps of a phase
hw run H5                 # runs until a manual step or a failure
hw done H5.02 --pass --note "what the screen showed"   # records it and continues
hw record H6.03 --verdict pass --note "..." --attach file   # a step run by hand
hw photo name             # one webcam frame (HWBENCH_CAMERA, default /dev/video4)
hw report > report.md
hw mux stop
```

`run` exits 0 when the phase is complete, 3 when it waits for the operator and 1 when a step failed. A step that asks for values, such as a current reading, passes only with every `--value` it names. A failed step keeps its place; run it again with `run PHASE --only ID` or record what happened with `record`.

### Network

The badge joins a 2.4 GHz NetworkManager hotspot on the host. Its shared-mode dnsmasq must resolve the fixture name and log queries, which takes one root-owned file, `/etc/NetworkManager/dnsmasq-shared.d/zeniba-bench.conf`:

```text
address=/zeniba-fixture.test/10.42.0.1
log-queries
```

H0.07 creates the connection `zeniba-bench` with the SSID and key from `$BENCH/hotspot.json`. On NixOS the firewall drops DHCP, DNS and port 8443 from the hotspot interface. Accept that interface for the session; the rule lasts until a reboot or a firewall reload:

```sh
sudo iptables -I nixos-fw 1 -i wlp0s20f3 -j nixos-fw-accept
```

The badge's DNS queries then appear in `journalctl` as `dnsmasq[...]: query[A] ... from 10.42.0.x`.

H7.06 switches the hotspot off and on with `nmcli connection down|up zeniba-bench` and logs the host time of each switch, in its output and as a mark in the serial log. If anything fails or interrupts the step after it tried to switch the hotspot off, it switches the hotspot back on before the error goes up. The three sub-runs take about 450 s, 570 s and 320 s, about 22 minutes plus the resets.

## Live WebSocket soak (`wsbench.py`, N85)

`wsbench.py` is host-only. It opens plain `ws://` connections to the endpoint it is given and reads the answers. It never touches the badge's radio, flash, firmware or Wi-Fi settings, and it does not flash or reconfigure anything. Run it from the repository root with the standard library only:

```sh
python3 tools/hwbench/wsbench.py ws://HOST:PORT/ws --out ~/.local/state/zeniba-bench/ws-soak.json
```

The defaults are the N85 workload: 100 connect, echo and close cycles on their own connections, then a 600 s soak. In the soak, four logical peers send 64-byte messages at 256 payload bytes per second each, alternating text and binary. Five bursts of 2048 bytes leave all healthy peers at the same scheduled instant. Peer 4 is a stalled reader: it reads nothing for 60 s (`--stall-hold`), and the badge should close it. A fifth connection opened one second into the stall must get HTTP 503.

Checks: every healthy echo is exact and in order, nothing is missing, healthy peers' echo gaps stay under `--progress-gap` (2 s) overall and during the stall, healthy peers are not closed before the bench stops, the stalled peer is closed before then, the fifth connection gets 503 and every cycle completes. Messages the server starts itself (the N73 app's `tick N`) are counted as foreign and do not fail a run. The process exits 0 when every check passes, 1 when one fails and 2 for bad arguments.

Labels in the report: `logical_connections` holds the WebSocket peers this bench opened (soak peers, the fifth probe, cycles). `physical_associations` is marked `observed: false`. One laptop cannot show four Wi-Fi associations, so the report counts only the distinct local addresses. The endpoint host is always `[redacted]`. `--redact-file` removes more strings, one per line, and the output file is created with mode 600.

Short runs for testing use the same flags with smaller values, for example `--soak-seconds 3 --stall-at 0.6 --stall-hold 1.2 --fifth-offset 0.2 --cycles 4`. `--rate-bps` changes the paced rate, which must stay 256 for the N85 run. `--stall-hold 0` turns the stalled reader off. Host tests use an in-process endpoint on loopback (`test_wsbench.py`) and never reach a badge.

### Things the first session learned

- Each image enumerates under its own USB name (stock `Pimoroni_..._MicroPython_<serial>`, board test `Raspberry_Pi_Pico_<SERIAL>` in upper case, candidate `..._ZenibaOS_V1_candida_<serial>`), so the mux matches the serial number only.
- The MicroPython images from P04 on, the candidate included, keep up to 2 KiB of console output written before the host reopens the port after a reset, enough for the candidate's boot log of about 1.2 KiB ([HF15](../../docs/v1-hardware-fixes.md#hf15--boot-lines-survive-until-the-host-opens-the-usb-console)). Before HF15 they kept 256 bytes and lost or reordered the rest, as the stock image still does. The board test image is unchanged. Steps that need a boot line from those images wait for a later one, or ask the badge again (the board test's `diag`).
- In the candidate's USB disk mode the serial port stays up beside the drive. After an eject the badge resets 250 ms later, and `eject()` waits for the port to drop and return and for a shell boot line.
- Ctrl-C at the console stops the candidate's shell. A soft reset (Ctrl-D) runs it again and keeps the always-on timer; a hard reset restarts that timer at 2021.
- The shell prints `foreground clock launched` before the app's `start()` has returned. A step that needs the app running must also watch for `failed to start` for a moment: `fail_on` and `settle` in `phases.py`.
- Console checks are regular expressions over the badge's own wording. Before writing one, read the line in the source (`self.log(...)` in `experiment/launcher/zeniba_shell.py` and the extensions): worker labels come from `app.json`, so the worker logs as `Minutely`.
- In P08 the operator presses A the moment PRESS A appears, and HOME while the clock is frozen. A relayed prompt arrives too late for the fixture's 20 s pause.
- Tell the operator before every P08 run which screens follow, and that A on a `COLD BOOT` screen starts a run. RESET leads to that screen, so a press of RESET instead of HOME spoils the run without looking like a fault.
- A MicroPython soft reset is not a fresh start for the hardware. It disables pin interrupts and stops PWM. Check state after a soft reset as well as after a hard one before blaming a driver.
- The badge caches DNS answers, so the number of queries in the hotspot's log is not the number of requests. Read the worker's `STARTS`, or hand out answers with a short lifetime (`max-ttl=1` in the dnsmasq file above).
- To test whether the badge saw a button, let the badge watch the pin and end the test itself (`machine.mem32[0xd0000004]` is the SIO input register), so the operator is never racing a time window.
