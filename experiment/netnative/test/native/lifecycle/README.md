# Native owner lifecycle (N80)

`run.sh` builds the N52 radio binding on its own unix port
(`zeniba-netlifecycle`, AddressSanitizer and UBSan) with the real `claim.rs`,
`mode.rs` and `scan.rs` behind the radio bridge of
[`../radio/radio_bridge.rs`](../radio/radio_bridge.rs), and runs
[`test_lifecycle.py`](test_lifecycle.py). Then it plants eleven mutants, one at
a time, and requires each to fail the case it names. The N01 and N02 replays
are a separate check, `netnative-lifecycle-replays`, which runs the existing
`test/native/run.py` scripts for `legacy`, `clock_sync`, `handover_queue`,
`owner_stop`, `home`, `sleep`, `reconnect`, `save_during_download`,
`trial_failed` and `usb`, with their ten replay mutants.

## Model or production

This directory tests the native binding. Some of the sequences it drives are
the sequences the binding documents, and no production path runs them yet.
Those cases are marked MODEL in the test file and listed here:

- `usb_handoff_offline`, `wake_rejoins_saved_selection`: the owner stop, then
  `znr_force_stop()`, then a new owner joins the saved selection. The binding's
  contract in [`znet_radio.h`](../../../../../firmware/runtime/znet_radio.h)
  describes this order for Sleep and USB handoff. Nothing in firmware calls
  `znr_force_stop()`.
- `stale_callback_after_reset`: `zo_shutdown()` is the runtime's own step at a
  soft reset, and it does run in production
  (`zeniba_soft_reset_begin()` in
  [`firmware/runtime/zeniba_runtime.c`](../../../../../firmware/runtime/zeniba_runtime.c)).
  The `znr_reset()` that follows it is the harness's: `soft_reset()` in the
  test binding calls it, and nothing in production does.

## What the cases cover

| Case | Lifecycle rule |
| --- | --- |
| `walkup_stop_releases_and_rejoins` | Walk-up claim with takeover, open hotspot and two clients; the owner stop releases the claim, the saved selection rejoins, the old object refuses, a second stop changes nothing. |
| `crash_takes_the_stop_path` | The same `zt.stop()` call as the walk-up case, on a plain hotspot. It exercises no crash handling: the runtime has none for this binding. It checks that an ordinary end rejoins without a reboot. |
| `protected_stop_rejoins` | A protected hotspot stopped by its owner rejoins like an open one. It has no mutant of its own: the release-without-rejoin mutant is caught by the walk-up case first. The key is not checked: the link snapshot has no key field, so a key leak could not show there. |
| `stale_generation_stop_ignored` | A stop of generation 2 does not release the claim of generation 1 of the same slot. |
| `home_hold_keeps_claim` | Home holds the foreground: a worker of another slot stopping or claiming changes nothing, and the clients stay. |
| `owned_worker_stop` | A worker that holds the radio releases it when its stop arrives, and its object refuses afterwards. This is the stale-object path, not a foreign release. |
| `forced_switch_by_takeover` | Traffic keeps a holder without takeover from switching, and a claim cannot steal the radio. After release, a takeover grant may interrupt the traffic. The old holder's calls are then refused: this is the foreign-release `EPERM` case. |
| `failed_cleanup_on_stop_reboots` | A cleanup that fails on an owner stop asks for the recovery reboot once and publishes an I/O failure. |
| `usb_handoff_offline` | MODEL. The owner stop, then the forced shutdown stop; a rejoin the release started ends offline with no interface. |
| `wake_rejoins_saved_selection` | MODEL. After the handoff, a new generation joins the saved selection with no name. |
| `stale_callback_after_reset` | MODEL for the reset of the claim. A watch of an ended VM delivers nothing after `zo_shutdown()`; the reset ends the hotspot and rejoins; a stop of the old instance changes nothing; the new VM gets only its own events. |

The peers are scripted: the access point clients (`CLIENTS`) and the station
join (`JOIN`) of the radio driver in `radio_bridge.rs`. Names and keys are
synthetic.

## Mutants

Each mutant must fail its named case: the owner stop, the forced stop and the
reset not reaching the service (`znet_radio.c`); a failed cleanup that does not
reboot; a stop that ignores the generation; a stop that releases any slot's
claim; a worker's stop that never releases; a disruptive change allowed without
takeover; a forced stop of a settled station that does not go offline; a
release that never rejoins; and a reset that does not end the operations of the
old VM (the test binding's `soft_reset()`).

## Gap: the Processes stop and the radio hooks

This is a finding of N80, not a passing check. Each link of the chain is
listed with its file, so the gap can be closed one link at a time.

1. The walk-up example's `stop()` is not called by the shell
   ([`../../../examples/walkup/main.py`](../../../examples/walkup/main.py)).
   Nothing in the built image calls it, and apps have no teardown callback.
2. The runtime's `teardown()` in
   [`firmware/runtime/zeniba_runtime.c`](../../../../../firmware/runtime/zeniba_runtime.c)
   calls `zo_stop_slot()` and no binding's owner-stop hook. The N45 patch
   ([`patches/n45-runtime-service.patch`](../../../patches/n45-runtime-service.patch))
   adds `znlg_owner_stopped()` after `teardown()` for every Stop, and on the Launch
   path when a launch tears down an earlier generation of the slot
   (`previous_generation != 0`). Both calls reach only the legacy facade (N41),
   not the radio. No production code calls the radio's `znr_owner_stopped()`.
3. The shell does call an owner-stop hook when an instance ends:
   `ended()` in [`experiment/launcher/zeniba_shell.py`](../../../../launcher/zeniba_shell.py)
   calls `svc.instance_stopped(slot, gen)`. That is
   `sv_instance_stopped` in
   [`firmware/runtime/zeniba_net_service.c`](../../../../../firmware/runtime/zeniba_net_service.c),
   which calls `znlg_owner_stopped()` and not the radio.
4. The radio is not in any image. `ZNET_WITH_RADIO` is defined by no image,
   patch or CMake file, and the N45 service does not include `znet_radio.h`. So
   `znet.claim_radio`, which the walk-up example needs, does not exist in the
   netnative image at all.
5. The radio's other hooks have no production caller either.
   `znr_force_stop()` (shutdown, Sleep, USB handoff, recovery) and `znr_reset()`
   are called only from `znet_radio.c` itself and from the test bindings. The
   N45 patch calls `znb_reset()`, which resets the module's own tables
   (`modznet.c`) and does not reach `znr_reset()`. So Sleep, USB handoff and a
   new VM do not reach the radio in production.

So a Processes stop leaves a walk-up hotspot up and its claim held until the
next owner change, and no Sleep, USB or VM reset releases the radio. This test
proves the native side only: that the hooks, when called, release the claim,
rejoin the saved selection and refuse stale objects. It does not prove any
production path.

Closing the gap needs the shell or runtime call sites (items 2, 3 and 5), the
radio enabled in an image (item 4), and the walk-up stop wired into the app
path (item 1). Those are outside this row: `console.py`, the shell, the V1
filesets and the native image inputs are not changed here.

## Not covered

USB and Sleep through the shell's own paths, the production service with live
TLS peers during these lifecycles, the Home screen, and any retail badge
behaviour. The replays cover the shell paths on the V1 and native fixtures;
hardware evidence is the H01 and H03 gates.
