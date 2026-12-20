# Walk-up service (N79)

`main.py` runs a walk-up hotspot for visitors. It claims the radio with
takeover, starts an open hotspot (or a protected one when `KEY` is set), binds
plain HTTP port 80 once the access point is up, enables the local portal when
`PORTAL` is true and advertises `_http._tcp` as "Tufty". The status screen
shows:

- `NETWORK`: "Open network" or "Protected network". The key is never shown.
- `ADDRESS`: the direct URL `http://192.168.4.1/`, shown once the listener is
  up. It works with the portal off and when the phone suppresses its captive
  browser.
- `PORTAL`: `off`, `pending`, `on` or `failed`.
- `CONTROL`: `walk-up app` while the app holds the radio, `saved network`
  after a clean release, `release failed` when the release was refused.
- The phase in the title bar and a note line for refusals and link loss.

## Controls

- A toggles the portal while the listener is up. A press while the previous
  portal request is pending is refused with "Portal busy".
- Stop comes from Processes. The stop closes the listener, which tears down
  the portal and the advertisement, cancels the timer, unwatches, and releases
  the claim so the saved network is restored. A second stop does nothing.
- Link loss closes the listener and the portal. The listener and the portal
  come back on the next link up, with the portal as last chosen.

## Run

Copy `main.py` into a ZenibaOS app folder. The shell hands its display object
to the app with `attach(sh)`, which needs `fill` and `text` in the
`zeniba_shell.py` form, then `present()`. Without it the app draws nothing.
Button wiring (A to `press_a()`) and the Processes stop are the shell's to
call; this row does not change the shell.

The host check `netnative-walkup-tests` runs the app on a plain unix port
against recording stubs of `znet`, `_zeniba` and the display, so it proves the
app's own state machine, not the radio or the HTTP and portal bindings. Those
bindings are covered by `netnative-portal-tests`, `netnative-http-server-tests`
and `netnative-discovery-tests`. The real hotspot, phone clients, captive
probes and the Processes stop on hardware are the H03 gate and are not run
here.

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
