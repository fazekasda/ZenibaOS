# Writing apps for ZenibaOS V1

This guide is for people who write apps for the V1 badge release. It covers what an app package looks like, the callbacks and events your code receives, how imports and package files work, and the board API a foreground app draws with.

V1 has two process slots: one foreground app, dispatched on core 0, and one worker, dispatched on core 1. The V1 image is `tufty2350-v1-candidate` (see [V1 qualification](v1-qualification.md)). No badge has run the candidate, so this guide describes the code and its host tests, not observations on hardware. Where this guide gives a limit or a constant, it names the commit the values were read from.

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

Limits, read from `experiment/packages/zeniba_packages.py` at commit `cc4142d`:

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

Tufty 2350 matches exactly the layout `{"width": 160, "height": 120, "format": "rgb565"}`. For naming rules, case and how the launcher discovers packages, see [app packages and assets](packages.md).

## Callbacks

Your entry file defines module-level functions. The loaded module is the app object.

| Callback | Called when | Notes |
| --- | --- | --- |
| `start(ctx)` | The launcher starts the app | Runs after the entry module is loaded |
| `on_event(ctx, kind, arg)` | An event is delivered to the app | Events are queued; see [Events](#events) |
| `after()` callback `(ctx, handle)` | After `ms` have passed, then every `period_ms` if given | `_zeniba.after(ms, callback[, period_ms])`. Ticks that delivery missed merge into one. Delays run up to 2,000,000 ms |
| `listen()` callback `(ctx, handle)` | The handle is completed | `_zeniba.listen(callback)`. Completions that arrive before delivery merge into one |

`ctx` is the tuple `(slot, generation)`, which identifies this running instance.

Callbacks run one at a time per app: the instance's dispatcher runs them in turn, so a long callback delays everything else of that app. To leave, return `_zeniba.EXIT` from a callback, or raise `SystemExit`; the app exits. Any other exception stops the app with status Raised.

Each instance has eight operation entries. Timers from `after()`, `listen()`, IPC requests and registrations, and network transfers all share them. When all eight are in use, a new one raises `RuntimeError("too many operations")`.

The IPC callbacks are covered in [Services between apps](#services-between-apps-zeniba_ipc). Part 2 of this guide adds that section.

## Events

| Kind | Name | Who receives it | Argument |
| --- | --- | --- | --- |
| `0x4201` | `EV_BUTTONS` | Foreground | Mask of buttons pressed since the last event: A `0x10`, B `0x08`, C `0x04`, UP `0x02`, DOWN `0x01` |
| `0x4202` | `EV_RESUMED` | Foreground | `0`. Delivered when a Home hold ends, after the events queued during the hold. Redraw here |
| `0x4E10` | `EV_NET` | A worker that uses the network | `0`. The `zeniba_net` facade is in the instance's module cache |
| `0x4E01` | `EV_READABLE` | A worker that uses the network | Transfer identity; the facade decodes it with `end_id()` |
| `0x4E02` | `EV_END` | A worker that uses the network | Transfer identity; the facade decodes the result with `end_code()` |

HOME is the shell's event and is never delivered to an app.

Each instance queues at most eight events. `post_event` returns `Full` beyond that. A long callback delays everything else of that app, because the dispatcher runs one callback at a time.

## Imports and files

An import from an app resolves against its own instance only, in this order:

1. The instance's module cache.
2. Non-extensible built-in modules, such as `gc`, `sys` and `_zeniba`.
3. Package files: `<name>.py`, `<name>.mpy`, or a directory `<name>/` for a submodule.
4. Extensible built-in modules, such as `json` and `os`, so a package file can shadow them.

Anything else raises `ImportError`. An app never sees frozen modules, `sys.modules`, `sys.path`, the working directory or another package's files. Module names must be identifiers. Sources and `.mpy` files are read whole into the heap, at most 64 KiB each.

`_zeniba.read(name)` returns a package file as bytes. `_zeniba.path(name)` returns its absolute path, for APIs that open files themselves. Names are package-relative, at most 96 bytes, and no component may be `.` or `..`, so two packages can both read `asset.txt` and each gets its own.

The built-ins an app uses are `_zeniba` (timers, operations, package files), `_zeniba_board` (display and RTC, foreground only) and `zeniba_ipc` (requests and services, see [Services between apps](#services-between-apps-zeniba_ipc)).

`zeniba_net` is not a built-in module. The system puts the network facade into the worker's module cache before the first event, and the worker imports `zeniba_net` inside the `0x4E10` event (part 2 of this guide covers the network API).

## The board API

`_zeniba_board` is the drawing and clock API. Every call runs on core 0 only and raises `RuntimeError` elsewhere, so the foreground may draw and a worker that calls it gets `RuntimeError`. The framebuffer is 160 × 120 RGB565 in static SRAM and never reaches Python.

| Call | Result |
| --- | --- |
| `fill(x, y, w, h, color)`, `text(x, y, s, scale, color)` | Draw into the 160 × 120 RGB565 framebuffer |
| `present(vsync=False)` | `0`, or `1` while a frame is still pending or on the wire |
| `rtc()` | PCF85063A status: 0 ok, 1 unset, 2 invalid, 3 I/O error, 4 not initialised |
| `rgb(r, g, b)` | Helper |
| `WIDTH`, `HEIGHT` | The framebuffer size, 160 and 120 |