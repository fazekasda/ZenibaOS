# Service discovery and IPC (S01)

Task S01 of the [V1 plan](v1-implementation-plan.md#2-services-storage-and-recovery) lets one process find another by a stable service name and exchange small Python values with it. A weather worker keeps its latest reading while the dashboard is closed. When the dashboard opens, it looks up `weather`, sends `"latest"` and receives `{"temperature_c": 22.4}`. This page is the reference for app and shell authors and for the people who change the runtime.

The module is part of the shared runtime, so every image built from it (P04, P05, P07 and the P08 candidate) carries it. No badge has run it yet. The host checks below exercise the badge's C code unchanged. On-device evidence waits for the candidate's retail run.

## The guest API

Guests import `zeniba_ipc`, a built-in module. Every call acts on the instance whose callback is running on the calling thread and raises `RuntimeError` outside a callback. Callbacks run on the instance's own dispatcher, one at a time, like `after()` and `listen()` callbacks.

| Call | Result |
| --- | --- |
| `register(name, handler)` | `OK`, or `BUSY` if another live instance holds `name`. The calling instance serves `name` until it unregisters or stops. `handler(ctx, rid, value)` runs once per request. A second `register()` from the same instance raises `RuntimeError`. |
| `unregister()` | `True` if the instance had a name. Requests it has not answered end with `PEER_GONE`. |
| `lookup(name)` | A token for the current registration of `name`, or `None` |
| `request(service, value, callback[, timeout_ms])` | A request ID (a positive int), or `MISSING`, `BUSY` or `LIMIT`. `service` is a name or a token. `callback(ctx, rid, status, value)` runs exactly once, unless the request is cancelled. `timeout_ms` defaults to 2,000 and may be 1 to 60,000. |
| `reply(rid, value)` | `True` if the reply was stored. `False` if the request had already ended: it timed out, its client cancelled or stopped, or it was answered before. |
| `cancel(rid)` | `True` if this instance's request was still outstanding. Its callback will not run, and a later reply is dropped. |

A worker and a client:

```python
# apps/weather/worker.py
import zeniba_ipc as ipc

latest = {"temperature_c": None}

def on_request(ctx, rid, value):
    if value == "latest":
        ipc.reply(rid, latest)
    else:
        ipc.reply(rid, {"error": "unknown request"})

def start(ctx):
    ipc.register("weather", on_request)
    # A timer updates `latest` once a minute.
```

```python
# apps/dashboard/main.py
import zeniba_ipc as ipc

def on_reply(ctx, rid, status, value):
    if status == ipc.OK:
        show(value["temperature_c"])
    elif status == ipc.TIMEOUT:
        show_message("weather worker did not answer")
    else:  # PEER_GONE
        show_message("weather worker stopped")

def start(ctx):
    rid = ipc.request("weather", "latest", on_reply, 1000)
    if rid < 0:
        show_message("weather worker not running" if rid == ipc.MISSING else "busy, try again")
```

The handler can also keep the `rid` and answer from a later callback, for example after its own HTTPS fetch completes. The request stays outstanding until the reply, the client's timeout or the end of either instance.

### Statuses

All codes are module constants. Every failure code is negative.

| Constant | Value | Where it appears | Meaning |
| --- | --- | --- | --- |
| `OK` | 0 | `register()`, callback | Registered, or the server replied. The callback's `value` is the reply. |
| `MISSING` | -1 | `request()` | No live registration under that name, or the token names a registration that has ended |
| `BUSY` | -2 | `request()`, `register()` | The service already holds `QUEUE_DEPTH` requests it has not taken, or the name is held |
| `LIMIT` | -3 | `request()` | The caller already has `OUTSTANDING` requests that have not ended |
| `TIMEOUT` | -4 | callback | No reply before the deadline. `value` is `None`. |
| `PEER_GONE` | -5 | callback | The server stopped, raised, exited or unregistered before replying. `value` is `None`. |

`MISSING`, `BUSY` and `LIMIT` come back from `request()` immediately and nothing is held. `TIMEOUT` and `PEER_GONE` always arrive through the callback, so a request ends in exactly one place.

### Values

Requests and replies are copied by value. The receiver gets new objects, so mutating them never changes the sender's data, and two references to one list arrive as two lists.

| Python type | Encoding |
| --- | --- |
| `None`, `True`, `False` | 1 byte |
| `int` | 9 bytes. -2^63 to 2^63 - 1; anything outside raises `OverflowError`, checked before any byte is written. |
| `float` | 9 bytes, IEEE double on the wire. The badge's floats are single precision. |
| `str` | 3 bytes plus its UTF-8 length |
| `list` | 3 bytes plus its items |
| `dict` | 3 bytes, then per entry 2 bytes plus the key's UTF-8 length plus the value. Keys must be `str`. |

Only those exact types are accepted. Tuples, bytes, sets, subclasses and other objects raise `TypeError`, as does a dict key that is not a `str`. A value that contains itself raises `ValueError`, and so does nesting deeper than `NEST_MAX` containers or an encoding longer than `MSG_MAX` bytes. Binary payloads are outside V1. These checks run in the sender's callback, before anything is queued, so a refused `request()` holds nothing and a refused `reply()` leaves the request answerable.

### Limits

| Constant | Value | What it bounds |
| --- | --- | --- |
| `MSG_MAX` | 512 | Encoded bytes of one request or reply |
| `NEST_MAX` | 8 | Containers inside one value, counting the outermost |
| `OUTSTANDING` | 4 | Requests one instance has that have not ended, including ended ones whose callback has not run yet |
| `QUEUE_DEPTH` | 4 | Requests waiting for one service to take them |
| `NAME_MAX` | 16 | Bytes in a service name: `a`–`z`, `0`–`9`, `_`, `-` and `.`, starting with a letter |
| `TIMEOUT_DEFAULT_MS`, `TIMEOUT_MAX_MS` | 2,000, 60,000 | Request deadline |

Each outstanding request and each registration also uses one of the instance's eight operation entries, shared with `after()`, `listen()` and network transfers. When all eight are in use, `request()` and `register()` raise `RuntimeError("too many operations")`.

## Lifetime rules

**Discovery grants no control.** A token or a name gives the right to send requests and nothing else. Stopping a worker still follows the [supervisor's rules](supervisor.md#slots-instances-and-generations): the wearer, the OS or the instance that spawned it. A client that found an independent worker by name gets `DENIED` from `_zeniba.stop()`.

**A token names one registration.** `lookup()` returns a token for the current holder of a name. When that worker stops and a new one registers the same name, the old token is `MISSING`. Requests by name always reach the current holder. Use a token to make sure a sequence of requests reaches one session; use the name to follow restarts.

**Requests end with their server.** When a server stops for any reason, its registration goes first. Every request it had taken or that was waiting for it ends with `PEER_GONE`. A request ID belongs to one server instance, so a new worker registering the same name cannot answer an old request, and its `reply()` returns `False`.

**Requests end with their client.** When a client stops, its requests are dropped. The server's `reply()` returns `False`, a queued request never reaches the server, and nothing reaches the instance that takes over the slot.

**Endings wait in the request, not in a queue.** A client that is not taking events, such as a foreground held by Home, still holds at most `OUTSTANDING` requests. A reply, timeout or `PEER_GONE` is stored with its request, and the callback runs when the client next takes events. A full event queue delays that callback and never drops it. Timeouts keep counting while the client is held.

**One request at a time.** The server's handler runs once per request, oldest first. A long handler delays the next request and the server's other callbacks. A handler that raises is an ordinary exception: the runtime stops that instance and its clients get `PEER_GONE`.

## Choosing the limits

No badge has measured IPC yet, so the limits come from the linked candidate image and from the host build of the badge's code.

- **Static SRAM.** The table is 4,448 bytes of `.bss`: eight records of 36 header bytes and 512 payload bytes, plus two 32-byte registrations. The P08 audit checks the record array's size and section in the linked ELF. The P08 candidate had 217,668 bytes of static SRAM out of 532,480 before S01 and has 222,184 with it ([lifecycle gate](lifecycle-gate.md#the-candidate-image)). The 4,516 added bytes are about 1.5% of the SRAM left for stacks, the malloc arena and radio buffers. Doubling `MSG_MAX` would double that.
- **Stacks.** A request or reply encodes into a 512-byte buffer on the caller's stack, and delivery decodes from one. Core 1's thread stack is 16 KiB ([lifecycle gate](lifecycle-gate.md#timeline-and-measurements) records its watermark). Encoding recurses at most `NEST_MAX` levels.
- **GC heap.** Decoding the worst message, 169 empty lists in a 512-byte list, takes 12,224 bytes of heap on the 64-bit unix port; 86 short dict keys take 6,912. Badge objects are half that size, and the GC heap lives in 8 MB of PSRAM.
- **Operation entries.** Four requests leave four of the eight operation entries per instance for timers, network transfers and a registration.
- **Fairness.** Two clients of four records each fill the table exactly, so one instance can never take records the other needs. `BUSY` comes only from a full service queue.

The [lifecycle gate](lifecycle-gate.md#timeline-and-measurements) records SRAM and PSRAM peaks on the badge. When the retail run measures queued IPC under the combined workload (task U02), revisit `MSG_MAX` and `QUEUE_DEPTH` against those peaks.

## How it works

| File | Contents |
| --- | --- |
| [`zeniba_ipc.c`](../firmware/runtime/zeniba_ipc.c), [`.h`](../firmware/runtime/zeniba_ipc.h) | The registry and request records. Plain C, no MicroPython. |
| [`zeniba_ipc_py.c`](../firmware/runtime/zeniba_ipc_py.c), [`.h`](../firmware/runtime/zeniba_ipc_py.h) | The `zeniba_ipc` module, the value codec and delivery |
| [`zeniba_runtime.c`](../firmware/runtime/zeniba_runtime.c) | Port functions, delivery in `dispatch()`, `zi_poll()` in `run()`, `zi_stop_slot()` at teardown |
| [`tests/host_ipc.c`](../firmware/runtime/tests/host_ipc.c) | The table with the operation table and the Rust supervisor |
| [`tests/unix/zipc`](../firmware/runtime/tests/unix/zipc), [`test_ipc.py`](../firmware/runtime/tests/unix/test_ipc.py) | The module and codec on the unix port |

The architecture puts the service registry and request deadlines in the supervisor. Both dispatchers must reach the records, and the supervisor may only be called from core 0, so they live in a C table beside the [operation table](instance-loader.md#operations-and-late-completions) instead. The supervisor stays the authority on instance lifetime. Every record names its client and server as (slot, generation), and core 0 checks registrations against the supervisor's occupant on every `run()` pass.

A request is one record in static SRAM. The client's `request()` encodes the value on its stack, reserves a record, opens a `ZO_KIND_IPC_REQUEST` operation for its callback, copies the bytes in and signals the server. The server's registration is a `ZO_KIND_IPC_SERVICE` operation. Core 0 posts both kinds like any other operation event, and the dispatcher hands them to `zi_deliver()` instead of calling the callback with the handle. The server's delivery takes the oldest waiting request, copies its bytes out under the lock and decodes them outside it. It signals itself again while more wait. The reply goes into the same record, and the client's delivery copies it out, frees the record, closes the request's operation and only then decodes. A record moves through reserved, queued, serving and done, and only its client frees it, apart from the cases below.

A request expires once the 32-bit monotonic microsecond timer reaches its deadline, comparing the two as a signed difference. The deadline instant itself counts as expired. Every deadline lies at most 60 s ahead, far inside the 2^31 µs (about 35 minutes) that the signed comparison handles across the timer's wrap. Three places apply the same rule. Each reads the timer only after it holds the lock and decides in the same critical section, so time spent waiting for the other core never makes an expired request look live. Whichever runs first ends the request with `TIMEOUT`, which happens only once because the record then holds its ending:

- the server's delivery skips an expired queued request, so its handler never sees it,
- `reply()` to an expired request ends it with `TIMEOUT` and drops the reply, so a late reply never beats the deadline, even when core 0 has not polled,
- `zi_poll()` ends what neither of them reached, such as a request to a server that never takes it.

Core 0 runs `zi_poll()` before it posts operations on every `run()` pass:

- a queued or serving request past its deadline ends with `TIMEOUT`,
- a record whose client handle is no longer live is freed, which covers `_zeniba.cancel()` on a request ID,
- a registration whose service handle is gone or whose instance no longer occupies its slot is removed, and its requests end with `PEER_GONE`.

A Stop calls `zi_stop_slot()` before it cancels the slot's operations: it frees the requests the instance sent, removes its registration and ends what it owed. Every change happens under the operation table's spin lock. The IPC table never calls the operation table while holding it, and it signals handles only after releasing it. `host_ipc` checks that with one shared lock counter. `_zeniba.signal()` can complete an IPC handle like a `listen()` handle. Delivery then finds nothing ended and runs no guest code.

`_zeniba.stats()["ipc"]` returns, in order: registrations, unregistrations, requests, requests taken, replies, results delivered, timeouts, `PEER_GONE` endings, `MISSING` refusals of requests, by name or token, `BUSY` refusals of requests and registrations, `LIMIT` refusals of requests, stale replies, records freed because their client went away, the deepest service queue, the most records in use and the longest message.

### Packages

The [project brief](project-brief.md#installing-apps-over-usb) lets `app.json` declare a worker's service name. Task S04 owns that field. A worker registers its name itself from `start()`, and S04 should validate a declared name with the same rule (`zi_name_valid()`) so the launcher can refuse a bad manifest before launch.

## Host checks

```sh
nix build .#checks.x86_64-linux.runtime-host-abi
nix build .#checks.x86_64-linux.runtime-host-loader
nix build .#checks.x86_64-linux.tufty2350-p08-lifecycle
nix flake check
```

`runtime-host-abi` runs `host_ipc` against the host build of the supervisor and the real operation table. It plays core 0 and both dispatchers, including Stop teardown:

- names, tokens and the one-name-per-instance rule,
- a round trip with replies in reverse order and a 512-byte message, then a second reply refused,
- `BUSY` from a full queue with two clients, and `LIMIT` once a client's requests were taken,
- `TIMEOUT` while queued and while serving, with the late reply and late take dropped,
- deadlines with no `zi_poll()` at all: one microsecond before the deadline a take and a reply succeed; at the deadline the take skips the request and hands over the next live one, and the reply is refused. Each ends once with `TIMEOUT`, and a later poll ends nothing. Both windows run again with every deadline past the timer's wrap, and the poll agrees with them there,
- lock contention: the take, the reply and the poll each arrive one microsecond before the deadline and get the lock at the deadline. The take ends the expired head with `TIMEOUT` and hands the server the next live request in FIFO order, the reply is dropped, and the poll ends its request. Each ends exactly once, and all three run again across the timer's wrap,
- a worker stopped with one request taken and one queued: both end `PEER_GONE` once; a new worker under the same name gets a new token, the old token is `MISSING`, the old request ID is stale for both workers and the new session works,
- a client replaced with requests outstanding: the reply is dropped, the queued request never reaches the worker and the replacement hears nothing,
- a held foreground with its event queue full and all four requests ended while held: it keeps four records, gets `LIMIT`, and receives three replies and one timeout after resuming,
- a client that found an independent worker by name is `DENIED` stopping it, while the owner of a spawned worker may,
- `cancel()`, a request handle closed behind the table's back and a lost service handle,
- 20,000 random steps of requests, replies, timeouts and stops in both slots, checking the per-client and queue bounds and that every result reaches the instance that sent the request.

`runtime-host-loader` runs [`test_ipc.py`](../firmware/runtime/tests/unix/test_ipc.py) on the unix port with `zeniba_ipc_py.c` compiled unchanged. It checks round trips of every type, copies by value, every refused type, integers just past and far beyond both signed 64-bit ends (refused by `request()` and `reply()` with nothing held and the request still answerable) and both ends themselves, cycles through lists and dicts, the nesting and size limits at their edges, truncated and corrupt messages, and the guest calls through the same delivery path the badge uses: deferred replies, every status, both timeout windows with no poll, registration rules, timeouts, `PEER_GONE` and name reuse, a stopped client, cancel, a raising handler and a client that does not run for a second. After every case it checks that no operation, root or record is left behind. It prints the worst-case decode sizes quoted above.

The `tufty2350-p08-lifecycle` audit checks that the candidate links the module and its table, that the records are `.bss` of 4,384 bytes, and that only the adapter calls `zi_poll`, `zi_deliver`, `zi_stop_slot` and `zi_reset`. It writes the table size to `memory.txt`.

## On-device steps (deferred)

These steps wait for the retail run of the identified candidate and need the maintainer's approval to flash. They add no hardware claim here.

1. Flash the candidate named in the [lifecycle gate](lifecycle-gate.md#the-candidate-image) and run its gate first.
2. Register two packages with `_zeniba.register_package()`: a worker whose `start()` registers `weather` and answers `"latest"` after a 2-second timer, and a foreground that requests it every second with a 1,000 ms timeout and draws the status.
3. Record `_zeniba.stats()["ipc"]` and `MEM` lines with the worker answering, then stop the worker from system code and check that the foreground shows `PEER_GONE` and then `MISSING`. Start a new worker and check that requests succeed again.
4. Press Home with requests outstanding, wait 5 s, resume, and check that four endings arrive and `records_max` stayed at or below 8.
5. Compare SRAM and PSRAM peaks against the P08 run to confirm the limits above.
