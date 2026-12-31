# Writing apps for ZenibaOS V1

This guide is for people who write apps for the V1 badge release. It covers what an app package looks like, the callbacks and events your code receives, how imports and package files work, and the board API a foreground app draws with.

V1 has two process slots: one foreground app, dispatched on core 0, and one worker, dispatched on core 1. The V1 image is `tufty2350-v1-candidate` (see [V1 qualification](v1-qualification.md)). This guide describes the code and its host tests. [Session 3](evidence/v1-hw-session-3.md) records the retail badge observations. Where this guide gives a limit or a constant, it names the commit the values were read from.

## A package

An app is a folder under `apps/` on the badge's USB drive. The firmware mounts the drive at `/system`, so `apps/clock/` is `/system/apps/clock/`.

The smallest package is a folder with a single `main.py`. That makes it a foreground app. An optional `app.json` beside the entry file adds a worker, a service name or a display requirement. Every field of `app.json` is optional, the firmware reads the file as JSON and never runs it, and a field that is not in the table below makes the manifest invalid, so a typo is reported instead of ignored.

| Field | Value | Absent |
| --- | --- | --- |
| `v` | `1` | Treated as version 1 |
| `name` | The label the launcher shows, 1 to 32 UTF-8 bytes, no control characters | The folder name |
| `foreground` | Entry file of the foreground program, or `null` for none | `main.py` if the folder has one, else none |
| `worker` | Entry file of the background program, or `null` | No worker |
| `service` | Name the worker registers with [`zeniba_ipc`](ipc.md): 1 to 16 characters of `a`-`z`, `0`-`9`, `_`, `-` and `.`, starting with a letter. Needs `worker`. | No service |
| `display` | One display layout, or a list of 1 to 4. The foreground runs if any layout matches the badge. | No requirement |

Limits, read from `experiment/packages/zeniba_packages.py` on `main` at `5e7ad45`:

| Limit | Value |
| --- | --- |
| `app.json` file size | 1,024 bytes |
| Folder name | 51 bytes |
| Entry file name | 32 bytes |
| Any package file | 64 KiB |
| File name inside a package | 96 bytes; the whole path 123 bytes |
| Declared display layouts | 4 |
| Packages per scan | 64 |
| Label | 32 bytes |
| Service name | 16 characters |

Tufty 2350 matches exactly the layout `{"width": 160, "height": 120, "format": "rgb565"}`. For naming rules, case and how the launcher discovers packages, see [app packages and assets](packages.md). A folder may also carry an optional launcher icon, `assets/icon.bin`; [launcher icons](launcher-icons.md) says how to make one from a PNG.

## Callbacks

Your entry file defines module-level functions. The loaded module is the app object.

| Callback | Called when | Notes |
| --- | --- | --- |
| `start(ctx)` | The launcher starts the app | Runs after the entry module is loaded |
| `on_event(ctx, kind, arg)` | An event is delivered to the app | Optional. Without it the app's events are dropped. Events are queued; see [Events](#events) |
| `after()` callback `(ctx, handle)` | After `ms` have passed, then every `period_ms` if given | `_zeniba.after(ms, callback[, period_ms])`. Ticks that delivery missed merge into one. Delays run up to 2,000,000 ms |
| `listen()` callback `(ctx, handle)` | The handle is completed | `_zeniba.listen(callback)`. Completions that arrive before delivery merge into one |

`ctx` is the tuple `(slot, generation)`, which identifies this running instance.

Callbacks run one at a time per app: the instance's dispatcher runs them in turn, so a long callback delays everything else of that app. To leave, return `_zeniba.EXIT` from a callback, or raise `SystemExit`; the app exits. Any other exception stops the app with status Raised.

Each instance has eight operation entries. Timers from `after()`, `listen()`, IPC requests and registrations, and network transfers all share them. When all eight are in use, a new one raises `RuntimeError("too many operations")`.

The IPC callbacks are covered in [Services between apps](#services-between-apps-zeniba_ipc).

## Events

| Kind | Name | Who receives it | Argument |
| --- | --- | --- | --- |
| `0x4201` | `EV_BUTTONS` | Foreground | Mask of buttons pressed since the last event: A `0x10`, B `0x08`, C `0x04`, UP `0x02`, DOWN `0x01` |
| `0x4202` | `EV_RESUMED` | Foreground | `0`. Delivered when a Home hold ends, after the events queued during the hold. Redraw here |
| `0x4210` | `EV_LOCALTIME` | Foreground | `0`. A new `zeniba_time` is in the instance's module cache: the first one, or one after the wearer changed the offset or the clock format. Redraw here |
| `0x4E10` | `EV_NET` | A worker that uses the network | `0`. The `zeniba_net` facade is in the instance's module cache |
| `0x4E01` | `EV_READABLE` | A worker that uses the network | Transfer identity; the facade decodes it with `end_id()` |
| `0x4E02` | `EV_END` | A worker that uses the network | Transfer identity; the facade decodes the result with `end_code()` |
| `0x4220` | `EV_WEARER` | Foreground and worker, only while the wearer shares the profile | `1`: the `zeniba_wearer` snapshot is new or changed. `0`: the wearer stopped sharing ([The wearer's profile](#the-wearers-profile-zeniba_wearer)) |

HOME is the shell's event and is never delivered to an app.

Each instance holds at most eight pending events (`EVENT_QUEUE_DEPTH = 8` in `firmware/src/supervisor/mod.rs`). A ninth event is refused with `FULL` (-5) and dropped. A long callback delays everything else of that app, because the dispatcher runs one callback at a time.

## Imports and files

An import from an app resolves against its own instance only, in this order:

1. The instance's module cache.
2. Non-extensible built-in modules, such as `gc`, `sys` and `_zeniba`.
3. Package files: `<name>.py`, `<name>.mpy`, or a directory `<name>/` for a submodule.
4. Extensible built-in modules, such as `json` and `os`, so a package file can shadow them.

Anything else raises `ImportError`. An app never sees frozen modules, `sys.modules`, `sys.path`, the working directory or another package's files. Module names must be identifiers. Sources and `.mpy` files are read whole into the heap, at most 64 KiB each.

`_zeniba.read(name)` returns a package file as bytes. `_zeniba.path(name)` returns its absolute path, for APIs that open files themselves. Names are package-relative, at most 96 bytes, and no component may be `.` or `..`, so two packages can both read `asset.txt` and each gets its own.

The built-ins an app uses are `_zeniba` (timers, operations, package files), `_zeniba_board` (display and RTC, foreground only) and `zeniba_ipc` (requests and services, see [Services between apps](#services-between-apps-zeniba_ipc)).

`zeniba_net` is not a built-in module. The system puts the network facade into the worker's module cache before the first event, and the worker imports `zeniba_net` inside the `0x4E10` event ([The network (workers)](#the-network-workers) covers the network API).

`zeniba_wearer` is not a built-in module either. While the wearer shares the profile, the system puts a read-only snapshot into each running app's module cache and posts `EV_WEARER` (`0x4220`). Without sharing, importing it raises `ImportError` ([The wearer's profile](#the-wearers-profile-zeniba_wearer)).

### Saving files

Your app can be stopped at any time, also by Sleep, and the system does not close its files. **Save with `with open(...)`. If you keep a file open, call `flush()` right after `open()` and after each write, in the same callback.** Otherwise the old file can close later and overwrite what your app saved after its restart, with no error ([what was seen](file-access.md#open-finding-a-stopped-apps-file-when-the-app-starts-again-or-its-package-is-deleted)).

```python
def save(text):
    with open("/system/notes.txt", "w") as f:
        f.write(text)
```

`with` prevents the late overwrite, not a half-written file after a forced stop.

Use full paths, such as `/notes.txt`, and not `os.chdir()`. The badge has one current directory, so `os.chdir()` in an app also moves the plain names of its worker ([what the cores share](file-access.md#above-the-lock)).

### Local time (`zeniba_time`)

`zeniba_time` is not a built-in module either. In an image with the Date & time page, the system puts a `LocalTime` object into the foreground's module cache as `zeniba_time` and then posts `EV_LOCALTIME` (`0x4210`). It may arrive after `start()` has run, so import it each time you draw and fall back to UTC while the import raises `ImportError`:

```python
def zone():
    try:
        import zeniba_time
    except ImportError:
        return None
    return zeniba_time
```

| Call | Result |
| --- | --- |
| `offset()` | Minutes ahead of UTC, -720 to 840 in steps of 15 |
| `h24()` | `True` for a 24-hour clock, `False` for 12-hour |
| `label()` | `"UTC+05:30"` and the like |
| `local(t)` | The `rtc()` tuple, which is UTC, moved to local time: `(year, month, day, hour, minute, second, weekday)`, across any change of day, month or year |

The object is a copy for this instance. Changing it changes nothing else, and a new one replaces it after every change of the wearer's settings. It cannot write settings or set the clock. A worker does not get it. [Date and time](date-time.md) describes the page.

## The board API

`_zeniba_board` is the drawing and clock API. Every call runs on core 0 only and raises `RuntimeError` elsewhere, so the foreground may draw and a worker that calls it gets `RuntimeError`. The framebuffer is 160 × 120 RGB565 in static SRAM and never reaches Python.

| Call | Result |
| --- | --- |
| `fill(x, y, w, h, color)`, `text(x, y, s, scale, color)` | Draw into the 160 × 120 RGB565 framebuffer |
| `present(vsync=False)` | `0`, or `1` while a frame is still pending or on the wire |
| `rtc()` | `(status, time)`: the PCF85063A status, 0 ok, 1 unset, 2 invalid, 3 I/O error, 4 not initialised, and a time tuple `(year, month, day, hour, minute, second, weekday)` |
| `rgb(r, g, b)` | Helper |
| `WIDTH`, `HEIGHT` | The framebuffer size, 160 and 120 |
## Example: the clock

The clock is the reference foreground app. It reads the real-time clock with `_zeniba_board.rtc()`, draws the time, and schedules the next redraw with `z.after(1000, tick, 1000)`, one second later. The RTC holds UTC. If the system has put `zeniba_time` into the app's modules ([local time](#local-time-zeniba_time)), the clock shows local time in the wearer's format; otherwise it shows UTC and says so. When the RTC status is not 0 it draws "clock not set" instead of a time, and it redraws on `EV_RESUMED` (`0x4202`) after a Home hold ends and on `EV_LOCALTIME` (`0x4210`) when a new `zeniba_time` arrives. It uses no network, so it runs the same with or without Wi-Fi. `text()` draws the 5 x 7 firmware font, all printable ASCII in both cases, in cells of 6 x 8 pixels times `scale`, so `HH:MM` at scale 5 is 145 pixels wide. The colours and the stepped mark are the firmware screens' ([console design](console-design.md)); your app can use any RGB565 value.

```python
import _zeniba as z
import _zeniba_board as b

EV_RESUMED = 0x4202
EV_LOCALTIME = 0x4210
DAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
NAVY, BLUE, RULE = 0x0064, 0x116C, 0x2AB2
WHITE, SOFT, CYAN, AMBER = 0xF7BF, 0xA5FC, 0x47BD, 0xFE8B
# The stepped Z and its speed stripe, in units of the mark's scale.
MARK = ((0, 0, 9, 2, CYAN), (5, 2, 3, 1, CYAN), (4, 3, 3, 1, CYAN), (2, 4, 3, 1, CYAN), (1, 5, 3, 1, CYAN),
        (0, 6, 9, 2, CYAN), (10, 3, 4, 1, AMBER), (8, 4, 4, 1, AMBER))
OUT = [0, None]


def zone():
    try:
        import zeniba_time
    except ImportError:
        return None
    return zeniba_time


def draw():
    st, t = b.rtc()
    zt = zone()
    label, h24 = "UTC", True
    if st == 0 and zt is not None:
        t, label, h24 = zt.local(t), zt.label(), zt.h24()
    b.fill(0, 0, b.WIDTH, b.HEIGHT, NAVY)
    b.fill(0, 0, b.WIDTH, 22, BLUE)
    for x, y, w, h, c in MARK:
        b.fill(6 + x * 2, 3 + y * 2, w * 2, h * 2, c)
    b.fill(0, 22, b.WIDTH, 1, RULE)
    b.fill(0, 23, 42, 1, CYAN)
    if st != 0:
        b.text(8, 36, "--:--", 5, SOFT)
        b.text(3, 82, "clock not set", 2, AMBER)
        OUT[1] = None
    else:
        b.text(74, 8, "%s %04d-%02d-%02d" % (DAYS[t[6] % 7], t[0], t[1], t[2]), 1, WHITE)
        if h24:
            b.text(8, 36, "%02d:%02d" % (t[3], t[4]), 5, WHITE)
        else:
            b.text(8, 36, "%2d:%02d" % (t[3] % 12 or 12, t[4]), 5, WHITE)
            b.text(124, 96, "PM" if t[3] >= 12 else "AM", 2, AMBER)
        b.text(4, 100, label, 1, SOFT)
        # One 2-pixel step per second of the minute, the current one amber.
        b.fill(20, 84, 120, 3, BLUE)
        b.fill(20, 84, t[5] * 2, 3, CYAN)
        b.fill(20 + t[5] * 2, 82, 2, 7, AMBER)
        b.text(63, 96, ":%02d" % t[5], 2, CYAN)
        OUT[1] = "%02d:%02d:%02d" % (t[3], t[4], t[5])
    b.present()
    OUT[0] += 1


def tick(ctx, h):
    draw()


def start(ctx):
    draw()
    z.after(1000, tick, 1000)


def on_event(ctx, kind, arg):
    if kind == EV_RESUMED or kind == EV_LOCALTIME:
        draw()
```

To run it, copy `apps/clock` to the badge's `apps/` folder over USB disk mode, eject the drive, then choose it in Settings, Boot apps or press A on it in the launcher. [Reference apps and power states](reference-apps.md) covers installing both reference apps.

After Home, highlight the held foreground app and press **A (RESUME)** to return to the same instance. Its queued events run before `EV_RESUMED`. Selecting a different foreground replaces the held app and stops any worker it owns.

## Example: the minutely worker

The minutely worker pairs a background fetch with a service other apps can call. Its `app.json` names the worker and the service it registers:

```json
{"name": "Minutely", "worker": "worker.py", "service": "minutely"}
```

Install [worker.py](../apps/minutely/worker.py) alongside the manifest. To change the destination without editing Python, save one ASCII HTTPS URL in `apps/minutely/url.txt` on the USB drive, for example:

```text
https://example.com/updates
```

Eject to reboot. The worker reads the file at startup. The limit is 256 bytes plus an optional LF or CRLF. Omit the file to use `https://example.com/`. A malformed file can produce status `-1`. The chosen server must be trusted by the certificate in `/system/ca.der`.

The worker registers `minutely`, then a timer runs `fetch()` every 5,000 ms (`POLL_MS`), and `fetch()` starts a request only if the facade is there, no request is in flight, and at least 60,000 ms (`PERIOD_MS`) have passed since the last start, measured with the facade's `ticks_ms()` and `ticks_diff()`, so missed minutes add nothing. A `"latest"` request is answered at once with a copy of the current `LATEST` dict, and a `"next"` request is parked until the running transfer ends, up to 4 of them (`WAITING_MAX`); a `"next"` beyond the cap is answered at once as well. `LATEST` is the dict `{seq, status, t_mono, body_digest}`: each finished transfer bumps `seq`, records the terminal code from `result()` as `status` (or -1 when `open()` raised), the ticks at the finish as `t_mono`, and a rolling hash of the body as `body_digest`.

The client below is the fixture's tested client, `PEEK` in `experiment/refapps/test/refapps.py`:

```python
import zeniba_ipc as ipc
OUT = []


def cb(ctx, rid, status, value):
    OUT.append((status, value))


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == 0x4201 and arg & 0x10:
        ipc.request("minutely", "latest", cb, 1000)
    if kind == 0x4201 and arg & 0x08:
        ipc.request("minutely", "next", cb, 60000)
```

Running the worker and this client needs `wifi.json` naming the network, `/system/ca.der` holding a certificate for the URL's server, and a set clock, because a clock before 2025 ends every transfer with code 1; set it in Settings, Date & time, with Set manually or Sync now ([date and time](date-time.md)). Both [session 3](evidence/v1-hw-session-3.md) and the [automated resume test](evidence/v1-automated-resume.md) used an earlier installed worker. The automated Linux fixture exercises the USB override. See [reference apps and power states](reference-apps.md) for the full description.

## Services between apps (zeniba_ipc)

Apps talk through the built-in module `zeniba_ipc`. Every call acts on the instance whose callback is running and raises `RuntimeError` outside a callback. Calls and results, read from [IPC](ipc.md) and `firmware/runtime/zeniba_ipc.h` on `main` at `5e7ad45`:

| Call | Result |
| --- | --- |
| `register(name, handler)` | `OK`, or `BUSY` if another live instance holds `name`. The calling instance serves `name` until it unregisters or stops. `handler(ctx, rid, value)` runs once per request. A second `register()` from the same instance raises `RuntimeError`. |
| `unregister()` | `True` if the instance had a name. Requests it has not answered end with `PEER_GONE`. |
| `lookup(name)` | A token for the current registration of `name`, or `None` |
| `request(service, value, callback[, timeout_ms])` | A request ID (a positive int), or `MISSING`, `BUSY` or `LIMIT`. `service` is a name or a token. `callback(ctx, rid, status, value)` runs exactly once, unless the request is cancelled. `timeout_ms` defaults to 2,000 and may be 1 to 60,000. |
| `reply(rid, value)` | `True` if the reply was stored. `False` if the request had already ended: it timed out, its client cancelled or stopped, or it was answered before. |
| `cancel(rid)` | `True` if this instance's request was still outstanding. Its callback will not run, and a later reply is dropped. |

Statuses are module constants. Every failure code is negative:

| Constant | Value | Meaning |
| --- | --- | --- |
| `OK` | 0 | Registered, or the server replied |
| `MISSING` | -1 | No live registration under that name or token |
| `BUSY` | -2 | The service queue is full, or the name is taken |
| `LIMIT` | -3 | The caller already has 4 outstanding requests |
| `TIMEOUT` | -4 | No reply before the deadline |
| `PEER_GONE` | -5 | The server stopped or unregistered first |

Limits, from `firmware/runtime/zeniba_ipc.h` on `main` at `5e7ad45`:

| Constant | Value | What it bounds |
| --- | --- | --- |
| `MSG_MAX` | 512 | Encoded bytes of one request or reply |
| `NEST_MAX` | 8 | Containers inside one value |
| `OUTSTANDING` | 4 | Requests one instance has that have not ended |
| `QUEUE_DEPTH` | 4 | Requests waiting for one service |
| `NAME_MAX` | 16 | Bytes in a service name |
| `TIMEOUT_DEFAULT_MS` | 2,000 | Default request deadline |
| `TIMEOUT_MAX_MS` | 60,000 | Largest request deadline |

Requests and replies are copied by value: the receiver gets new objects, so mutating them never changes the sender's data. A value may be `None`, `bool`, `int`, `float`, `str`, `list`, or a `dict` with `str` keys; anything else raises `TypeError`. The checks run in the sender's callback before anything is queued, so a refused `request()` holds nothing.

Three rules to keep in mind:

- A name gives the right to send requests, nothing more. A client that found a worker by name gets `DENIED` from `_zeniba.stop()`; stopping a worker follows the supervisor's rules, not IPC.
- When a server stops for any reason, every request it had taken or that was waiting for it ends with `PEER_GONE`.
- A client that is not taking events, such as a foreground held by Home, still holds at most 4 outstanding requests: endings wait in the request, not in a queue, and timeouts keep counting while the client is held.

[IPC](ipc.md) covers tokens, value encoding, the eight operation entries and the rest.

## The network (workers)

A worker sees only its own module cache, so system code hands it the network in three steps:

1. The worker's `start()` has returned (its phase is running) and the shell's network service exists.
2. System code puts a `Facade` into the worker's module cache as `zeniba_net`.
3. The module posts `EV_NET` (`0x4E10`) to that worker generation. The worker must not touch the network before the event arrives.

The facade, from `experiment/refapps/zeniba_netapi.py` on `main` at `5e7ad45`:

| Call | Result |
| --- | --- |
| `open(url, deadline_ms=60000, idle_ms=15000)` | Queues one HTTPS GET owned by the calling instance and returns its `Transfer`, with a 1,024-byte buffer |
| `transfer(tid)` | The `Transfer` for an event's transfer ID |
| `end_id(arg)`, `end_code(arg)` | Decode a `0x4E02` event argument into its transfer ID and terminal code |
| `ticks_ms()`, `ticks_diff(a, b)` | The service's monotonic clock, which a rate rule measures with |

A transfer is read with `readinto()` on `EV_READABLE` (`0x4E01`), finished with `result()` on `EV_END` (`0x4E02`), and closed with `close()`. The events the service posts to the owner are `EV_NET` `0x4E10`, `EV_READABLE` `0x4E01` (transfer ID) and `EV_END` `0x4E02` (transfer ID in bits 15 to 0, terminal code in bits 23 to 16).

The limits, from `experiment/network-service/zeniba_net.py` and `zeniba_netapi.py` on `main` at `5e7ad45`: at most 2 transfers at once in total and 2 per app, URLs up to 256 bytes, a 1,024-byte buffer per transfer, and an overall deadline of 60,000 ms and an idle deadline of 15,000 ms by default.

Every transfer ends exactly once with one terminal code:

| Code | Name | Meaning |
| --- | --- | --- |
| 0 | `ok` | All body bytes delivered to the owner |
| 1 | `clock` | Clock before 2025, nothing sent |
| 2 | `link` | No association when needed, or it was lost |
| 3 | `dns` | Lookup failed |
| 4 | `connect` | TCP connect failed |
| 5 | `cert-chain` | Chain does not lead to the trust anchor |
| 6 | `cert-name` | Certificate does not name the host |
| 7 | `cert-time` | Certificate not valid at the badge clock |
| 8 | `tls` | Other handshake or record failure |
| 9 | `timeout` | Overall or idle deadline passed |
| 10 | `protocol` | Malformed or unsupported response |
| 11 | `http` | Status other than 200 |
| 12 | `truncated` | Connection ended early |
| 13 | `io` | Socket error after the handshake |
| 14 | `cancelled` | The owner called `close()` |
| 15 | `stopped` | The owner instance stopped |
| 16 | `shutdown` | System code shut the service down |

Codes 14 to 16 send no event, because the owner either caused the end or no longer exists. Every other code sends exactly one `EV_END`.

HTTPS validates the server's chain against the trust anchor `/system/ca.der`, a DER certificate of at most 4,096 bytes that the shell reads when the network starts. The response must carry one `Content-Length` value (repeated headers must agree), on HTTP/1.0 or HTTP/1.1, or `Transfer-Encoding: chunked` alone on an HTTP/1.1 status line; any other transfer coding, both headers together, or neither header ends the transfer with code 10 (`protocol`). Wi-Fi comes from `wifi.json` on the same drive; with no `wifi.json` the shell still creates the network service with the link off. The badge clock must read 2025 or later, or a transfer ends with code 1 and sends nothing. Wi-Fi comes back by itself after an outage: the service rejoins the network. A transfer that ended is never retried: the service sends each request at most once and never resends, follows a redirect or reopens a transfer after a failure, so any retry is the app's decision. The facade is a cooperative interface, not an isolation boundary. [Network service](network-service.md) and [reference apps](reference-apps.md) cover the rest.

## The wearer's profile (zeniba_wearer)

The wearer can type a name, an organization, a contact line and a device name on the [Profile page](profile.md). Apps get them only if the wearer turns on Share with apps, which is off by default. Then the foreground and the worker each get their own read-only snapshot as `zeniba_wearer`, followed by `EV_WEARER` (`0x4220`, argument 1). A change brings `EV_WEARER` with 1 again. When the wearer turns sharing off or the profile is reset, the snapshot is emptied and `EV_WEARER` comes with 0.

```python
def on_event(ctx, kind, arg):
    if kind == 0x4220:  # EV_WEARER
        import zeniba_wearer as w
        name = w.get("name") if w.shared() else ""
```

| Call | Result |
| --- | --- |
| `shared()` | `True` while the wearer shares the profile |
| `get(field)` | `"name"`, `"org"`, `"contact"` or `"device"`: the text, or `""` |
| `profile()` | A new dict of the four fields, `{}` while not shared |

The snapshot cannot change the settings, and what an app does to its copy reaches no other app. The wearer is told that an app may keep what it read, so an app should drop the text it shows or holds when `EV_WEARER` comes with 0. [Profile, "For app authors"](profile.md#for-app-authors-zeniba_wearer) has the details.

## When an app fails

A foreground that stops for any reason other than replacement returns the wearer to the launcher with the reason. The launcher texts, from [launcher.md](launcher.md) on `main` at `5e7ad45`:

| What happened | What the wearer sees |
| --- | --- |
| `start()` raised | `raiser failed to start: ValueError at line 5` |
| A callback raised | `crasher raised: ValueError at line 6` |
| `_zeniba.EXIT` or `SystemExit` | `exiter exited` |
| Saved name not found | `foreground 'ghost' is missing: no package 'ghost' in /system/apps` |
| A worker stopped | `Worker: badworker failed to start: RuntimeError at line 6` under the launcher title, and the worker slot is free for another worker |

The line number is the innermost traceback line the adapter reports. The badge names these exception classes by name (`EXC_NAMES` in `experiment/launcher/zeniba_shell.py`): `MemoryError`, `KeyboardInterrupt`, `RuntimeError`, `TypeError`, `ValueError`, `AttributeError`, `NameError`, `ImportError`, `OSError`, `LookupError`, `ArithmeticError`, `AssertionError`. The same table also names four codes that are not exceptions: `no registered app` (0xF0), `no context` (0xF1), `a native lock held` (0xF2) and `the wrong core` (0xF3).

## Owned workers

A foreground starts the worker of its own package with `_zeniba.spawn_worker(3)`, the constant `OWNED_REF` (`OWNED_REF = 3` in `experiment/launcher/zeniba_shell.py`). Before each launch the shell points `OWNED_REF` at that package's own worker entry, and the supervisor records the foreground as the owner, which `_zeniba.owner(WORKER)` reports. The supervisor stops an owned worker with its owner: replacing or stopping the foreground ends the worker. A worker the system spawned at boot is independent and survives foreground changes.

The results, from `firmware/runtime/zeniba_supervisor.h` on `main` at `5e7ad45`:

| Name | Value | Meaning |
| --- | --- | --- |
| `BUSY` | -1 | The slot is taken: reserved, stopping or occupied, so the spawn cannot succeed |
| `DENIED` | -2 | The requester may not do this: a worker instance, or a stop from someone who is neither system nor owner |
| `STALE` | -3 | The instance or `id` no longer occupies its slot |
| `STOPPING` | -4 | The instance is stopping and rejects new events |
| `FULL` | -5 | The instance's event queue, which holds eight, is full |

An owner stops its worker with `_zeniba.stop(1, gen)`, the worker slot 1 and the worker's generation. Anyone else gets `DENIED`, as the supervisor's rules say in [supervisor.md](supervisor.md).

A guest can start only its own package's worker. References 1 and 2 name an empty entry once each shell launch has been acknowledged, so `spawn_worker(1)` or `spawn_worker(2)` fails to start and runs no code, and a package without a worker fails with `ValueError` or "no registered app" ([launcher.md](launcher.md), reserved rows and owned workers).

## Limits

| Limit | Value | Kind |
| --- | --- | --- |
| `app.json` file size | 1,024 bytes | design limit |
| Any package file | 64 KiB | design limit |
| File name inside a package | 96 bytes, the whole path 123 bytes | design limit |
| Folder name | 51 bytes | design limit |
| Label | 32 bytes | design limit |
| Packages per scan | 64 | design limit |
| Events queued per instance | 8 | design limit |
| IPC requests outstanding per instance (`OUTSTANDING`) | 4 | design limit |
| IPC queue depth per service (`QUEUE_DEPTH`) | 4 | design limit |
| IPC message size (`MSG_MAX`) | 512 bytes | design limit |
| Service name (`NAME_MAX`) | 16 bytes | design limit |
| IPC deadline | 2,000 ms default, 60,000 ms maximum | design limit |
| Network transfers at once | 2 in total, 2 per app | design limit |
| Network URL | 256 bytes | design limit |
| Network buffer per transfer | 1,024 bytes | design limit |
| Network deadlines | 60,000 ms overall, 15,000 ms idle | design limit |
| Trust anchor `/system/ca.der` | 4,096 bytes | design limit |
| Firmware partition use | 1,582,336 bytes used, 514,816 bytes free | image figure |
| Static SRAM | 229,976 bytes | image figure |
| Button-to-pixel latency | 22 ms median, 68 ms at most, from the pin to the sent frame in the launcher | measured, without the finger and the panel |
| Callback duration | 577 ms the longest on core 1 in P08; keep yours far shorter | measured |
| Radio gaps | 149 ms the longest between service polls during a transfer in P08 | measured |
| Flash stalls | 58.7 ms the longest that one flash operation stops both cores | measured |
| SRAM and PSRAM peaks | arena 3,220 bytes, heap 8,131,136 of 8,259,072 bytes under P08's garbage load | measured |
| Battery current | 153 mA at 5.1 V from USB with the clock in front, 86 mA with the screen off, 48 mA asleep | measured |

The design limits are constants read from the `main` base named in the earlier sections of this guide. The image figures come from the candidate audit, `nix build .#checks.x86_64-linux.tufty2350-v1-candidate`, for the candidate image `b07fa13c…` (see [v1-qualification.md](v1-qualification.md)); [session 2](evidence/v1-hw-session-2.md) ran it on a badge, which is where the measured rows come from. The [V1 bench procedure](v1-bench.md) describes the instruments.

## Recovery

| Situation | What to do |
| --- | --- |
| An app fails at boot | The launcher opens with the reason. Fix the app over USB: copy the corrected files to the badge's drive. |
| An app keeps the badge from reaching the launcher | Hold C while the badge starts. The recovery screen opens with "C was held at start", no saved worker, no foreground and no Wi-Fi, and no extension runs. |
| A broken or deleted app | USB disk mode: the launcher's disk row (900), the recovery menu's "USB disk mode", or a double-tap of RESET. Copy the app again to the drive, then eject: the eject resets the badge into its saved apps. |
| An app you want gone | Files (row 220): open the package and press B to delete, then confirm. |
| A worker you want stopped | Processes (row 100): select the slot and press B. Stopping a foreground also stops the worker it owns. |
| A worker you do not want started at boot | Settings, Boot apps: set either slot to `None`. |
| A corrupt app volume | Storage and recovery (row 910): "Retry the app volume" first; if that fails, "Format the app volume", which erases only after three presses of B and keeps the private settings. |
| First boot after stock firmware | The settings volume is unmounted. Back up the badge first ([board services](board-services.md#1-back-up-the-badge)): the format erases the stock firmware's files on the settings volume. Storage and recovery (row 910): "Format settings volume", then confirm. |
| New firmware | Hold HOME/BOOT while pressing RESET. The RP2350 boot ROM drive appears before any firmware runs. |
| The console | Ctrl-C at the USB console leaves the shell; `zeniba_recovery.menu()` is the console recovery. |
