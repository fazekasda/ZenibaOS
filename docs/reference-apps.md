# Reference apps and power states (U04)

Two reference apps and two launcher rows. The apps are ordinary V1 apps,
installed over USB, not frozen into the image. The foreground app
`apps/clock` draws the RTC time and needs no network. The worker
`apps/minutely` fetches one HTTPS URL at most once per monotonic minute
through the network facade — the built-in URL, or one an optional
`url.txt` in the app folder names — and serves the latest result over IPC.
Row 300
"Screen off" blanks the panel while the apps keep running. Row 310 "Sleep"
stops both apps, ends every transfer and leaves the link, then blanks the
panel. `zeniba_netapi` and `zeniba_power`, the modules behind the facade and
the two rows, are shell extensions frozen into the U04 image beside
`zeniba_shell.py`. No badge has run this: everything below comes from the
host fixtures and the artifact audit.

## Installing the apps

Put `apps/clock` and `apps/minutely` into the badge's `apps/` folder over
USB disk mode (row 900, a launcher core row; rows 200-299 are U03's),
eject, and boot. Each folder needs an `app.json`: the clock's names no
worker, the worker's names the worker and its service
(`{"name": "Minutely", "worker": "worker.py", "service": "minutely"}`).
Then set the default selection by editing `/zeniba/selection.json`, or
with Boot apps in an image that includes U03 (the U04 image does not
contain U03), or pick them per boot in the launcher. The host
test copies the two apps this way and checks the installed worker is
byte-identical to the repository's.

The clock needs no network: it draws and repeats with or without Wi-Fi.
With no `wifi.json` the shell still creates the network service with the
link off. The worker's fetch needs Wi-Fi, so `wifi.json` must name a
network, and the HTTPS server's certificate is validated against the
trust anchor `/system/ca.der`, which the shell reads once when the
network starts (`zeniba_shell.py:132`). Without the anchor the shell
still joins and the transfer fails certificate validation. The worker
records the code from `result()`: `ERR_CERT_CHAIN` = 5 (the chain does
not lead to the provisioned trust anchor), `ERR_CERT_NAME` = 6 (the
certificate does not name the requested host) or `ERR_CERT_TIME` = 7
(the certificate is not valid at the badge's clock)
(`zeniba_net.py:37-39`). The status is 0 for OK, a positive `zeniba_net`
code for a failure, and `-1` only when `open()` raises or `result()` is
`None`.

## The clock

The whole app is `apps/clock/main.py`, 80 lines.

- `draw()` reads the RTC with `b.rtc()` (line 36). The RTC holds UTC.
  When the system has handed the app `zeniba_time` ([date and
  time](date-time.md#what-apps-see)), `zone()` finds it in the module
  cache and the time becomes local, in the wearer's 12h or 24h format,
  with the offset written under the face. Without it the clock shows UTC
  and writes `UTC` there (lines 27-41). When the status is unset
  (`st != 0`) it prints `--:--` and "clock not set" (lines 48-49) and
  records no time.
- Otherwise it prints `HH:MM` at five times the font size, so it reads
  from a few steps away, and `:SS` below it. In 12h format the hour has
  no leading zero and `AM` or `PM` sits beside the seconds. The date with
  the weekday name is at the top right. The bar between them grows by two
  pixels each second and starts again each minute.
- The face uses the colours of the firmware screens
  ([console design](console-design.md)). The app carries its own copy of
  the values and the mark: an app imports nothing from the shell.
- `start()` draws once and re-arms `tick()` with `z.after(1000, tick,
  1000)`, so the time is redrawn every second (lines 73-75).
- `on_event()` redraws on `EV_RESUMED`, `0x4202`, the event the shell posts
  after a Home hold ends and the foreground comes back, and on
  `EV_LOCALTIME`, `0x4210`, which follows each new `zeniba_time`
  (lines 16-17, 78-80).

There is no failure path to describe: the app never touches the network,
and an unset RTC is the only error state and is drawn as text.

## The minutely worker

The state machine is `apps/minutely/worker.py`. The constants at lines
17-23 are the limits: `URL = "https://example.com/"`, `URL_FILE =
"url.txt"`, `URL_MAX = 256`, `PERIOD_MS = 60000`, `POLL_MS = 5000`,
`WAITING_MAX = 4`.

- **start** (lines 144-149): loads the URL (below), registers the IPC
  service "minutely" with `on_request`, reports an invalid `url.txt`
  as the latest status (lines 147-148) and schedules `tick` every
  `POLL_MS` = 5000 ms.
- **EV_NET** (`0x4E10`, lines 153-157): the facade arrived in this
  instance's module cache as `zeniba_net`. The worker imports it from its
  own cache, keeps it, and calls `fetch()` once immediately. Before this
  event the worker has no network handle; `fetch()` returns without doing
  anything while it is `None` (line 83). Nothing is requested offline.
- **tick** (lines 130-141): counts the polls, answers parked "next"
  requests once they have been parked for `NEXT_POLLS` (11) polls, and then
  calls `fetch()`.
- **fetch** (lines 79-94): starts one request only if the facade is here,
  no transfer is in flight (`S["t"] is None`), the URL is not marked
  invalid, and `due()` says at least
  `PERIOD_MS` = 60000 ms passed since the last start, measured with
  `ticks_diff` on the service's monotonic clock (lines 73-76). The first
  fetch after EV_NET is always due. A start records its time in `S["last"]`
  and in `STARTS`, resets the digest and size, and calls `net.open(S["url"])`.
  `open()` raises only for a bad argument or when no handle is free
  (`zeniba_net.py:345-347`), never for a server that refuses or a link
  that is down: a refusal or a dead link ends through `EV_END` with a
  status, and for a link that never came up the reviewer saw status 2,
  `ERR_LINK`, once a minute. If `open()` does raise, the worker keeps no
  handle and calls `finish(-1, now)`: the reply carries status `-1` and
  the next attempt can only happen a minute later, because `S["last"]`
  was already set. Missed minutes add nothing: the rate rule
  measures from the last start, not from the last scheduled minute.
- **EV_READABLE** (`0x4E01`, lines 158-159): `read()` pulls the body in
  256-byte `readinto` chunks until the stream is empty (lines 97-110). Each
  byte folds into a rolling 32-bit digest, `d = (d * 31 + byte) &
  0xFFFFFFFF` (lines 107-108), and `S["size"]` counts the bytes.
- **EV_END** (`0x4E02`, lines 160-168): reads the last bytes, takes
  `result()`, closes the transfer and calls `finish()` with the service's
  end code, or `-1` when the end code is `None` (line 168).
- **finish** (lines 113-120): bumps `LATEST["seq"]`, records the status, the
  monotonic time and the digest as an 8-digit hex string, then replies to
  every waiting "next" client with a copy of `LATEST`.

The IPC service "minutely" answers two values (lines 123-127). "latest" is
answered at once with a copy of `LATEST`, which starts as `{seq: 0, status:
-1, t_mono: 0, body_digest: ""}` (line 29) and after a completed fetch is
`{seq, status, t_mono, body_digest}`. `body_digest` is the rolling 32-bit
fold of the body, not a cryptographic hash; it detects that the bytes
changed, nothing more. "next" parks the request id, with the poll count it
parked at, in a waiting list. The list is capped at `WAITING_MAX` = 4: a fifth
"next" while four wait gets the current `LATEST` at once instead of
parking. If the worker stops while a client waits, the unanswered request
ends with `PEER_GONE`, which the host test checks.

A "next" request is answered when the next fetch ends, or after `NEXT_POLLS`
= 11 polls of `POLL_MS` (about 55 s) with the latest result, whichever comes
first. `tick()` runs every `POLL_MS` 5000, counts the polls, and first
replies with `LATEST` to every waiter parked for `NEXT_POLLS` polls or more,
so a "next" parked before a fetch is answered within about 55 s. That only
beats the client's IPC timeout when the client passes a timeout of 55 s or
more: the ceiling is `ZI_TIMEOUT_MAX_MS` 60000 (`zeniba_ipc.h:42`) but the
default client timeout is `ZI_TIMEOUT_DEFAULT_MS` 2000 ms
(`zeniba_ipc.h:41`), so a client that keeps the default can already have
timed out before the early reply.

To point the worker at another server, put a `url.txt` in the installed
`apps/minutely` folder on the badge's public volume and reset. `start()`
reads it with `_zeniba.read("url.txt")` (lines 58-70), and reads it again
on every start, so a wake picks up an edit. Only a missing file uses the
built-in `URL`. Read errors and files over the loader’s 64 KiB limit return
the same failure status as malformed content. The file must hold one
valid URL: an ASCII `https://` URL of at most `URL_MAX` = 256 bytes, with
at most one trailing newline (`\n` or `\r\n`), and no other space, tab or
control character (`valid_url`, lines 33-55). Bytes that are not a valid
URL stop every request — no network call happens at all — and the failure
is reported as the latest status, `{seq: 1, status: -1, t_mono: 0,
body_digest: "00000000"}`, while the poll schedule keeps running. It is a
file in the app, not a setting; U04 adds no settings keys.

## The network facade

`experiment/refapps/zeniba_netapi.py` is frozen into the image. A worker
sees only its own module cache, so system code hands it the network: the
facade is put into the worker's cache as `zeniba_net` and the worker is
told with `EV_NET`, `0x4E10`. The worker must not touch the network before
the event arrives.

The hand-over (`hand_over`, lines 63-81) runs five checks before it acts,
and each loop pass re-runs them:

1. a worker process exists (`sh.procs[WORKER]`);
2. the shell's network service exists and the runtime runs (`sh.svc`,
   `sh.runtime`);
3. this (generation, service) pair has not already been handed the facade
   (lines 69-70), so a restart or a new service after quiesce and
   `start_defaults()` gets it again;
4. the worker slot still holds that generation and its phase is
   `PHASE_RUNNING` = 2 (line 71), so a facade never lands in a worker that
   was stopped or has not returned from `start()`;
5. the worker's module cache exists (lines 73-75).

Then it installs `Facade(sh.svc)` as `"zeniba_net"` in the cache and posts
`EV_NET` to that generation (lines 76-77). Every injection is recorded in
`INJECTED` (line 79). If any check fails nothing is handed over and no
request can happen: an offline clock-only boot injects nothing, which a
host test checks.

The hand-over runs from the "step" hook, not only from "started" (lines
83-86). At boot the shell starts the saved worker before `start_network()`
creates the service, so the "started" notice arrives while `Shell.svc` is
still `None`. The step hook is re-evaluated every loop pass, so the facade
lands as soon as both sides exist, in any order.

The `Facade` (lines 29-60) is what the worker sees of the network
service. It is a cooperative interface, not an isolation boundary: a
guest can reach the whole network `Service` through `zeniba_net._svc`
and through any `Transfer._svc`, and from there call `shutdown()`,
`leave()` and `configure()`, read `_config` (the Wi-Fi credentials) and
`_ca`, and get raw sockets. The reachable internals are listed in the
Limitations section. Real isolation would need a change in the S06
network service, which is outside U04. The facade offers:

- `open(url, deadline_ms=DEADLINE_MS, idle_ms=IDLE_MS)` queues a GET owned
  by the calling instance with `buffer=BUFFER` and returns its Transfer.
  The limits are `DEADLINE_MS` = 60000 and `IDLE_MS` = 15000 (lines 21-22),
  `BUFFER` = 1024 (line 23).
- `transfer(tid)`, `end_id(arg)` and `end_code(arg)` decode the event
  arguments the service posts.
- `ticks_ms()` and `ticks_diff(a, b)` expose the service's monotonic clock,
  which is what the worker's rate rule measures with.

The event numbers the facade posts are `EV_NET` = `0x4E10` (line 20),
`EV_READABLE` = `0x4E01` and `EV_END` = `0x4E02`, taken from
`zeniba_net` and mirrored on the class (lines 33-36, and
`worker.py:14-16`).

## Backlight level

The board lights the panel at its boot level 230 of 255
(`BACKLIGHT_DEFAULT` in `experiment/board-services/src/display.c`), also
after a soft reset. The board test and P08 keep that level. The shell runs
at the wearer's level, which Display in Settings saves
([display settings](display-settings.md)) and which is 128 until then. In an
image without those settings, such as this one, nothing has set a level, and
`attach()` registers `BACKLIGHT_ON` = 128 with `Shell.set_level()` as its
last step. That lights the panel when the display works, and every place
that lights it again calls `Shell.restore_level()`.
On the bench 128 drew about 51 mA less than 230 ([HF10](v1-hardware-fixes.md#hf10--ten-hours-on-the-battery-need-less-power)).
The PWM follows a gamma 2.8 curve, so 128 is about a quarter of the duty
and about half the perceived brightness.

The shell attaches its extensions after `init_board()` and before it
starts the saved apps, so the shell's first frame is already drawn at 128.
Between the board's init and `attach()` the panel is lit at 230 for the
clock check, the volume checks and the import of the other four
extensions, in the order of tens of milliseconds. After a hard reset the
panel shows black then, because the display init clears its memory; after
a soft reset it still shows the last frame. Recovery (the C gesture or an
unusable volume), the launcher that recovery opens, and USB disk mode
attach no extension and stay at 230.
Since SET00 the shell itself lights recovery opened from the launcher, its
erase confirmation and the USB disk screen at 230 too. Leaving them, it
restores the wearer's level
([launcher notes](launcher.md#input-idle-and-the-backlight-set00)).
When the display failed to start, `attach()` leaves the backlight alone,
as the shell leaves the panel alone.

## Screen off (row 300)

Row 300 "Screen off". Choosing it runs `blank()`: `resume()` returns a foreground that Home had held, the
"blank" screen opens, and the backlight goes to 0. The apps keep running
and their transfers complete: the screen-off host test completes a fetch
while the backlight stays at 0.

The blank screen receives every press, HOME included. The first press turns
the backlight to the wearer's level with `restore_level()`, and gives the display back:
`resume()` to the held foreground, or the launcher when nothing can be
resumed. That press is consumed by the blank screen and never
delivered to the app, so the foreground does not see the wake.

The backlight goes through `Shell.light()`, which logs an exception and
does not raise it, because a dark panel is not worth a crash.

A dark panel must never outlive the screen that made it dark. `STATE` keeps
a `dark` flag, set when `blank()` or `sleep()` blacks the panel and cleared
by `Blank.key()` and `wake()`. The step hook checks it every loop pass: if
the flag is set while the mode is neither "blank" nor "sleep", the screen
was left without a key, a foreground crash returning to the launcher for
example, and the backlight goes back to the wearer's level.
A host test boots a foreground that crashes while the blank screen is open
and checks the launcher comes back with the backlight at 128.

## Sleep (row 310)

Row 310 "Sleep". Choosing it runs `sleep()`. First `sh.quiesce()`: both slots stopped and verified empty, every
transfer ended, the link left. If quiesce fails, nothing sleeps: the shell
shows the message "Shutdown incomplete", the row returns `False` and the
backlight stays on. A host test pins a worker that does not
stop and checks sleep is refused.

When quiesce succeeds, the "sleep" screen opens, the backlight goes to 0,
and each loop pass waits `SLEEP_POLL_MS` = 15 ms longer through the step
hook `slow_poll()`, so input is polled slower while asleep.
The 15 ms sits under the shell's 20 ms slow-hook warning. While
asleep no timer fires a request: the host test runs two virtual minutes and
sees no new request and every pass wait exactly `SLEEP_POLL_MS`.

Any press wakes: the backlight goes to the
wearer's level, the launcher opens, and `start_defaults()` starts the saved worker and
foreground with higher generations and joins the network again. The new
worker gets the facade again and fetches again, which the host test checks
against `INJECTED`. The code does not check whether a restart succeeds:
`wake()` calls `start_defaults()` and returns, so a wake that cannot
restart an app leaves the launcher up with no error path in this module.

This is software sleep only. The MCU's dormant modes are not used in V1: the core keeps running and only the polling slows.

## Host tests

```
nix build .#checks.x86_64-linux.refapps-host-tests
```

The fixtures run the real Rust supervisor through `_zsv` against the
repository's apps and the two frozen modules. The board, the
`zeniba_ipc` stand-in and the radio are Python stand-ins too, beside the
C adapter and the network device. The network stand-in
(`experiment/refapps/test/fake/zeniba_net_device.py`) overlays the
launcher's radio stand-in with a scripted HTTPS server on the virtual
clock: every connection is one GET, and `HTTP["delay_ms"]` after
`connect()` is when the response arrives, with status `HTTP["status"]` and
body `HTTP["body"]` (lines 12-14). `requests` records the virtual time of
each connect. The URL cases patch the facade's `open` to record which URL
was requested. No socket, DNS or TLS runs, so the tests say nothing about a
real radio.

The twenty-nine cases, one line each, in run order:

- attach: both extensions attach, rows 300 and 310 list in order, and the
  backlight is 128;
- backlight: 128 after an ordinary boot and again after the next boot,
  230 in recovery, which attaches no extension, and no backlight call when
  the display failed;
- install: the apps copied in USB disk mode, ejected, and an ordinary boot
  finds them, with the installed worker byte-identical;
- clock-only boot offline: no `wifi.json`, the worker slot stays free, no
  join, the link stays off (the service may still exist with the link
  off) and the clock keeps drawing;
- netapi: `zeniba_net` arrives with EV_NET once the worker runs and the
  service exists, exactly once, and the transfer ends OK;
- clock-only boot offline: no facade handed out and no request made;
- netapi: a relaunched worker gets the facade again while the same service
  is up;
- netapi: with no network service nothing is handed over and the worker
  keeps running without the facade and without making a request;
- minutely: at most one request per monotonic minute over 10 virtual
  minutes, starts at least 60000 ms apart;
- minutely: a 3-minute block produces exactly one follow-up request, and
  later requests stay a minute apart;
- minutely: a request with no reply ends `ERR_TIMEOUT` and the next one
  starts a minute after the last start;
- minutely: no second request while one is in flight, even when a minute
  is due;
- minutely: an HTTP error status is reported, not success (a 500 comes
  back as `ERR_HTTP`, 11);
- minutely: a failed `open()` is reported as status -1 and the next try
  waits a minute;
- minutely: with no `url.txt` the built-in URL is fetched and the transfer
  ends OK;
- minutely: a valid `url.txt` overrides the URL, one request goes to the
  file's URL and no other, a trailing newline accepted;
- minutely: an invalid `url.txt` makes no request at all and reports status
  -1 as the latest, while the poll schedule keeps running;
- minutely: `valid_url` accepts one ASCII https URL up to 256 bytes with one
  trailing newline and rejects everything else (empty file, wrong scheme,
  embedded space or newline, non-ASCII bytes, 257 bytes);
- minutely: at most `WAITING_MAX` = 4 waiting "next" requests, a fifth is
  answered at once, the list is cleared after each fetch, and every waiter
  got the fetch that ended after it parked;
- minutely: a parked "next" is answered with LATEST after `NEXT_POLLS` = 11
  polls, before the 60 s IPC timeout (not before 50 s, within 55 s);
- minutely: the latest result over IPC as `{seq, status, t_mono,
  body_digest}`, and a waiting "next" ends with `PEER_GONE` after the
  worker stops;
- screen off across a fetch: the transfer completes with the backlight at 0
  until a press, the press restores 128, and the wake press is consumed;
- screen off: a foreground that crashes while blank restores the backlight
  to 128 when the crash returns to the launcher;
- screen off: HOME also wakes the screen, resumes the held app, and the
  press is not delivered to the app;
- screen off: no slow-poll wait while the blank screen is open;
- sleep: both slots free, no transfers, the link left, backlight 0, no
  timers, no requests while asleep, and wake restarts with higher
  generations and a fresh facade, with the backlight at 128;
- sleep: refused while a slot does not stop;
- power: the slow-poll wait runs only while asleep, none while awake and
  none after waking;
- clock: redraws at once on EV_RESUMED, before its next tick.

Thirty-three mutants (`experiment/refapps/test/refapps_mutants.py`), each a
minimal edit that a check must catch:

| Mutant | What it removes | Check that must fail |
| --- | --- | --- |
| Sleep row not registered | the `add_row` for row 310 | rows in order |
| facade handed over without the start event | the `post` of EV_NET | the worker's transfer ends OK |
| hand-over ignores the worker generation | the generation half of the handed-over check | the relaunched worker generation got the facade |
| hand-over without the service check | the `sh.svc is None` guard | nothing is handed over without a service |
| no minute limit | the `PERIOD_MS` test in `due()` | at most 10 requests in 10 virtual minutes |
| second request while one is in flight | the in-flight guard in `fetch()` | never two requests in flight |
| missed minutes replayed | coalescing, `S["last"]` steps by `PERIOD_MS` instead of jumping to now | exactly one follow-up request |
| HTTP errors reported as success | the end code, `finish(0, ...)` | an HTTP 500 is reported as ERR_HTTP |
| open failure not reported | `finish(-1, now)` when `open()` raises | a failed open is reported as status -1 |
| next answered at once | the waiting list for "next" | PEER_GONE after the worker stops |
| no cap on waiting requests | the `WAITING_MAX` cap | the fifth 'next' is answered at once, four wait |
| waiting list never cleared | the reset of the waiting list in `finish()` | the waiting list is empty after the next fetch |
| parked next never answered early | the `NEXT_POLLS` early reply in `tick()` | a parked next is answered within 55 s |
| next answered at the next poll | NEXT_POLLS = 11 becomes 1 | a parked next is not answered before 50 s |
| next answered a poll late | NEXT_POLLS = 11 becomes 12 | a parked next is answered within 55 s |
| url.txt contents ignored | the `valid_url` result in `load_url()`, always the built-in URL | the file's URL replaces the built-in one |
| an invalid url.txt still fetches | the `url_bad` guard in `fetch()` | no request with an invalid url.txt |
| an invalid url.txt is not reported | the `finish(-1, 0)` in `start()` | the failure is the latest status, reported once |
| oversized file crashes the worker | skip the loader error handler | a file over the loader limit leaves the worker alive |
| URL length limit removed | the `URL_MAX` test in `valid_url()` | invalid url.txt rejected (257 bytes) |
| https scheme not required | the `https://` prefix test | invalid url.txt rejected (http) |
| URL whitespace and control characters allowed | the character loop in `valid_url()` | invalid url.txt rejected (embedded newline) |
| URL non-ASCII bytes allowed | the ASCII byte check, decode becomes utf-8 with replacement | invalid url.txt rejected (non-ASCII byte) |
| blank screen ignores HOME | waking on the HOME bit in `Blank.key()` | HOME wakes the blank screen and resumes the app |
| wake press delivered to the app | the press consumption on the blank screen | the wake press is consumed |
| step hook does not restore the backlight when the dark screen is left | the `dark` flag check in `slow_poll()` | the backlight is back on |
| sleep ignores a failed quiesce | the refusal when quiesce fails | sleep refused while a slot does not stop |
| slow-poll wait while awake | the asleep guard on the sleep wait | no wait while awake |
| slow-poll wait while blank | extends the asleep guard to also match MODE_BLANK | no wait while the blank screen is open |
| wake without start_defaults | the restart of the saved apps | wake restarts the saved apps with higher generations |
| clock ignores EV_RESUMED | the redraw in `on_event()` | the clock redraws on EV_RESUMED |
| wake sets full brightness | `BACKLIGHT_ON = 128` becomes 255 | the blank-screen key restores the shell's level 128 |
| attach does not set the level | the `set_level()` call at the end of `attach()` | attach sets the backlight to 128 |
| attach lights a display that failed | `set_level()`, which skips a failed display, replaced by a direct backlight call | no backlight call when the display failed |

### Results

Linux host run with the oversized-file regression case included.

```
135 checks
refapps: ok
mutants: 34 passed of 34
refapps host tests: ok
```

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-u04-refapps` runs
`experiment/refapps/audit.py` against the built image and the U01 launcher
image it extends:

- identity: the UF2 version string names the U04 image and the ELF's board
  name is "Pimoroni Tufty 2350 (ZenibaOS U04 refapps)", not U01's;
- layout: `experiment/storage/layout.py` on both images, and frozen
  bytecode growth of at most `GROWTH_MAX` = 65536 bytes;
- the frozen code is the tested source: `zeniba_netapi.py`,
  `zeniba_power.py` and `zeniba_shell.py` are frozen module names, and
  every string constant of the two new modules and of `zeniba_shell.py` is
  in the image;
- nothing else changed: no function changed size against U01 with an empty
  allowlist, no function was added, and static SRAM is U01's.

The apps are not in the image. `experiment/refapps/default.nix` freezes
only `zeniba_netapi.py`, `zeniba_power.py` and U01's `zeniba_shell.py`
beside the launcher, and the build compares the frozen `zeniba_shell.py`
byte for byte with U01's; `apps/clock` and `apps/minutely` reach a badge
only through USB disk mode.

Historical: for the image built on the head of PR #26 (V1 closure), whose tree is
squash-merged into `main` unchanged, the UF2 SHA-256 was
`c3260194ce215a030c2b17b62880b01110749852fd86e4c7e57ca700f6a52d59`
(3,138,048 bytes) and the audit passed 18 checks. The growth is 2,592 bytes
of frozen bytecode, all of it `.rodata` (+2,584 bytes, `.text` unchanged):

| Quantity | U01 | U04 | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,566,116 B | 1,568,708 B | +2,592 B (frozen bytecode) |
| Firmware partition free | 531,036 B | 528,444 B | -2,592 B |
| Static SRAM | 229,976 B | 229,976 B | 0 |

## Commands

```sh
nix build .#tufty2350-u04-refapps                         # image; fails on a layout violation
nix build .#checks.x86_64-linux.refapps-host-tests        # app, facade and power fixtures, mutants
nix build .#checks.x86_64-linux.tufty2350-u04-refapps     # artifact audit against U01
nix flake check                                           # everything
```

## What still needs a badge

No badge has run any of this. Every row below is open:

| Question | Status |
| --- | --- |
| A real USB copy of the two apps and eject on a host computer | Not run; the fixture's host write mounts the raw partition on the build host |
| HTTPS to a real server with `/system/ca.der` and a set clock | Not run; the stand-in has no socket, DNS or TLS |
| One request per monotonic minute over an hour on the real clock | Not run; the fixture spans 10 virtual minutes and a 3-minute block |
| The transfer completing with the backlight off | Not run; the fixture blanks with the stand-in radio |
| Current draw asleep versus awake | Not measured |
| Wake latency, and higher generations, on the badge | Not run |
| The panel staying dark while the foreground draws | Not run; the fixture watches the stand-in's backlight level |
| The RTC holding a set time | Not run; the facade uses `check_clock=True`, so with an unset RTC every request ends `ERR_CLOCK` |
| Real Wi-Fi leave timing on Sleep, and rejoin timing on wake | Not run; the fixture leaves and joins with the stand-in radio. [Session 3](evidence/v1-hw-session-3.md) verified automatic rejoin while awake and after an offline boot (H7.06) |
| The worker on core 1 calling the facade while core 0 polls the service | Not run |
| TLS heap use with a real certificate chain | Not run; the stand-in has no TLS |
| Button response at the slower polling rate while asleep | Not run |
| `ticks_ms` wrap in the worker's minute limiter | Not run; the fixture spans 10 virtual minutes |
| The hand-over guard that checks the worker's occupant and phase (`zeniba_netapi.py:71`) | Checked only on the badge; on the host core 1 is still inside `start()`, so the guard cannot be reached |
| Editing `url.txt` on the badge over USB and resetting | Not run; the fixture writes the volume on the build host |

## Limitations

- One transfer at a time per worker: `fetch()` returns while a transfer is
  in flight (`worker.py:81`), so a slow server delays the next minute's
  request instead of overlapping it.
- The URL is the built-in constant (`worker.py:17`) or one from an optional
  `url.txt` in the installed app folder; an invalid `url.txt` stops every
  request. Changing it means editing the file on the badge; U04 adds no
  settings keys.
- Software sleep only: the MCU's dormant modes are not used in V1,
  so sleep saves the panel and the radio, not the
  core.
- The body digest is a rolling 32-bit fold (`worker.py:105-106`), not a
  cryptographic hash. It detects change, not tampering.
- "next" waits are capped at `WAITING_MAX` = 4 (`worker.py:22`). A fifth
  caller is answered with the current result at once rather than parked.
- A "next" request is answered when the next fetch ends, or after
  `NEXT_POLLS` = 11 polls of `POLL_MS` (about 55 s) with the latest result,
  whichever comes first. A "next" answered early carries the `LATEST` of
  the last completed fetch, not of a fetch that starts later. On the badge a
  timer delivery that is a full poll late merges the missed polls into one,
  so under heavy load the poll count can lag real time and the early reply
  can come after 60 s.
- The facade is not an isolation boundary. A guest reaches the whole
  network `Service` through `zeniba_net._svc` (`zeniba_netapi.py:39`)
  and through any `Transfer._svc` (`zeniba_net.py:155`), and from there
  can call `shutdown()` (`zeniba_net.py:427`), `leave()`
  (`zeniba_net.py:312`) and `configure()` (`zeniba_net.py:296`), read
  `_config`, which holds the Wi-Fi credentials, and `_ca`
  (`zeniba_net.py:267-268`), and get raw sockets. A cooperative worker
  follows the facade; a curious one does not have to. Real isolation
  needs a change in the S06 network service, which is outside U04.
