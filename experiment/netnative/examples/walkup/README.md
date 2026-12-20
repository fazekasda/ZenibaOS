# Walk-up service (N79)

Image support: none. `znet.claim_radio` is in no built image. See
[the native reference](../../../../docs/network-native-reference.md#compatibility-matrix).

`main.py` runs a walk-up hotspot for visitors. It claims the radio with
takeover, starts an open hotspot (or a protected one when `KEY` is set), binds
plain HTTP port 80 once the access point is up, enables the local portal when
`PORTAL` is true and advertises `_http._tcp` as "Tufty". The status screen
shows:

- `NETWORK`: "Open network" or "Protected network". The key is never shown.
- `ADDRESS`: the direct URL `http://192.168.4.1/`, shown only while the phase
  is `up`. It works with the portal off and when the phone suppresses its
  captive browser.
- `PORTAL`: `off`, `pending`, `on` or `failed`.
- `CONTROL`: `walk-up app` while the app holds the radio, `saved network`
  after a clean release.
- The phase in the title bar (`starting`, `up`, `down`, `failed`, `busy`,
  `released`, `reboot`) and a note line.

## Teardown

Every teardown runs through `unwind()`: cancel the timer, close the listener
(which also tears down the portal and the advertisement), drop a pending portal
request, unwatch, and release the claim. Start failures, a busy port 80, link
loss, a closed listener and stop all use it, so the access point never stays
up after the app has given up on it.

- A failed release is retried once. A second failure keeps the claim recorded
  and reports phase `reboot` with the note "Reboot needed: release failed"; it
  is never shown as released. The app asks for the recovery reboot through
  `znet.request_reboot` when the binding provides it. The current binding does
  not, so the reboot is requested only by the native service's own failed
  cleanup (`znr_request_reboot`, see `firmware/runtime/znet_radio.h`). That is
  a gap: an app cannot request the reboot itself yet.
- After `unwind()` (phase `released`, `failed` or `reboot`) no event can open a
  listener or change the phase: `torn_down()` is checked for each event in the
  batch and again in the link handlers, so a LINK UP or DOWN queued before the
  teardown is dropped.
- `stop()` is idempotent: after a clean release a second call does nothing.
- An unexpected listener close (`CLOSED`) leaves phase `up`, drops the URL and
  the pending portal request, and waits for the next link up.

## Controls

- A toggles the portal while the listener is up. A press while the previous
  portal request is pending is refused ("Portal busy") and queues nothing.
- Link loss closes the listener and the portal. The next link up rebuilds the
  listener and enables the portal again if it was on.

## Gap: Processes stop is not wired (deferred to N80)

A follow-up is required before this row is fully met: a shell call site that
calls `stop()` on Processes stop, or the native `znr_owner_stopped()` hook it
belongs beside. The row stays open until that call site is tested on the real
Processes path.

Nothing in the built image calls `stop()` when the user stops this app from
Processes. Apps have no teardown callback: they leave only by returning
`_zeniba.EXIT` or raising `SystemExit`, and the shell's teardown
(`firmware/runtime/zeniba_runtime.c`, `teardown()`) does not reach the radio.
The native radio exposes the hook the shell would call, `znr_owner_stopped()`,
which the header says belongs beside `zo_stop_slot()`. A grep of `firmware/`
finds no caller of it, so today a Processes stop does not release this app's
claim, and the access point stays up until the next owner change.

The shell call-site wiring is outside this row (the shell files are not in
scope here). It is deferred to N80, which exercises Processes stop. Until then
the stop path is tested only by calling `stop()` directly, and the real
Processes path is not tested.

## Run

Copy `main.py` into a ZenibaOS app folder. The shell hands its display object
to the app with `attach(sh)`, which needs `fill` and `text` in the
`zeniba_shell.py` form, then `present()`. Without it the app draws nothing.
Button A calls `press_a()`; the shell does not call it yet, which is outside this
row.

## What the checks prove

`netnative-walkup-tests` runs the app on a plain unix port against recording
stubs of `znet`, `_zeniba` and the display. It proves the app's own state
machine: claim with takeover, open and protected hotspot, listener, portal
enable and disable, link loss, listener close, the unwind on each refusal,
stop and its idempotence, the retry and reboot-needed path of release, and
sixteen mutants that must each fail their named case. It does not run the
radio, the HTTP or portal bindings, a phone, the captive probes or the
Processes path. Those bindings are covered by `netnative-portal-tests`,
`netnative-http-server-tests` and `netnative-discovery-tests`; the hardware
behaviour is the H03 gate.

`netnative-walkup-preview` renders the status screens from this file into
[`../../walkup-preview/previews`](../../walkup-preview/previews) as SVG and
fails if a text run leaves the 160 by 120 panel.

## Security note

An open AP and plain HTTP give no authentication or confidentiality. The page
is public demo data only. The protected mode uses a key kept in RAM. The app
has no credential-collection page and no forwarding.

## Limits

One listener with at most four clients, one portal request at a time, one
advertisement, and the single `/` page. Other paths get HTTP 404, and a
non-GET on `/` gets 405.
