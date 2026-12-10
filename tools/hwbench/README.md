# hwbench: the V1 hardware validation bench

`hwbench` drives the retail runs in [the V1 hardware validation plan](../../docs/v1-hardware-validation.md). It does the host side of each step (flashing, copying apps over USB disk mode, sending REPL commands, capturing the console) and stops to ask the operator for the steps only a person can do: pressing buttons, holding C at reset, reading the screen, plugging the cable.

Python 3 standard library only, so it runs from the bench shell without extra packages:

```sh
nix develop .#bench        # python3, mpremote, picotool, openssl
python3 -m unittest discover -s tools/hwbench -v
```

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
| `{"op": "write", "data": "<base64>"}` | `{"ok": true, "n": <bytes written>}`, or `{"ok": false, "error": "not connected"}` |
| `{"op": "mark", "label": "<text>"}` | `{"ok": true, "offset": <log size in bytes after the mark record>}` |
| `{"op": "status"}` | `{"ok": true, "connected": <bool>, "path": "<device>", "log": "<log path>", "offset": <log size in bytes>, "rx_bytes": <n>, "tx_bytes": <n>}` |
| `{"op": "stop"}` | `{"ok": true}`, then the mux closes the port and exits |

### Session directory (`evidence.py`)

A session lives outside the repository in a directory of mode 700, given by `HWBENCH_SESSION`. It holds `session.json` (board identity, image digests, repository commit, host), `steps.jsonl` (one record per step), `serial.jsonl` (the mux log), `mux.sock` and `attachments/`. Credentials never enter it: the Wi-Fi file and keys stay in the bench's private directory described in the plan.
