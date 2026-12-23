# Power settings and automatic brightness (SET07)

SET07 adds the Power page to Settings, the policy for the four rear lights, a stored choice for Wi-Fi power saving, and automatic brightness under Display. Everything is off until the wearer turns it on. The code is [`zeniba_power_page.py`](../experiment/setup/zeniba_power_page.py), frozen into the U03 image and the V1 candidate. It uses the SET04 board calls ([board services](board-services.md#power-sensing-and-rear-lights)) and SET03's `zeniba_wifi.set_power_save()` ([network configuration](network-config.md#radio-power-saving)).

No badge has run this. Every statement comes from the host fixtures and the image audits, and [what still needs a badge](#what-still-needs-a-badge) lists the rest. Nothing here is calibrated against hardware.

## The Power page

Settings lists it at order 30, between Display and Date & time.

| Row | Shows | A |
| --- | --- | --- |
| USB power | Yes or No, from `_zeniba_board.usb()` | Reads again |
| Battery | Millivolts from `battery()`, or Busy or Error | Reads again |
| Charge | `~` and the vendor curve's percentage | Reads again |
| Wi-Fi saving | On, Off, or N/A without the network module | Switches it and saves |
| Rear lights | Off, Low or High | Steps to the next and saves |

UP and DOWN move, C goes back to Settings and HOME to the launcher. The page reads USB and the battery when it opens, on A and every 5 s while it shows. It reads nothing while another screen shows.

The readings are rough, and the page says so. The badge cannot tell a charger from a computer, nor whether the cell is charging, so the page never says "charging". On USB power the battery and the percentage read high, and the detail line says that. The percentage follows the vendor curve, which reaches 100% at 3.64 V and ignores load, temperature and age. It is not a runtime estimate. The charge status pin is on the radio chip, and SET04 does not read it.

A save writes one file and an unchanged choice writes nothing, as on the Display page. A save that fails shows `Not saved` with the reason and leaves the old choice in the file and in use.

### Wi-Fi power saving

Off by default, as the P08 measurements need. A turns the radio's setting over first, then saves it:

- The radio refuses (the call raises): `The radio did not take it.`, nothing saved.
- The save fails: the radio goes back to the old setting.
- No `zeniba_wifi` in the image: the row shows N/A and A says it is not available.

At boot the shell attaches extensions before it imports `zeniba_wifi`, so `attach()` imports the module itself and calls `set_power_save(True)` when the file says on. That happens before the boot's first join. `zeniba_wifi` then applies it to every new network service: the wake from Sleep, the boot after USB disk mode. HF10 measured the gain at about 0.04 W.

### Rear lights

| Choice | Level of each LED (0-255) | Duty after the board's squaring |
| --- | --- | --- |
| Off (default) | 0 | 0 |
| Low | 48 | 3.5% |
| High | 128 | 25% |

The lights are dark whenever the panel is: the auto blank, U04's Screen off and Sleep, recovery, its erase question and the USB disk screen. They light again with the panel. The step hook decides once per loop pass and calls `lights()` only when the level changes. The `blank` and `wake` hooks act at once. USB disk mode stops the apps before it resets the chip, and the hook on their stop notices turns the lights off while the disk screen shows. The reset itself drives the pins low. With no app running the reset follows at once, and the lights stay lit for that moment.

With the choice Off the module never calls `lights()`, so the pins stay as the board left them at boot. A boot with the recovery gesture runs no settings code and the lights stay off. A `lights()` call that raises is logged once and tried again on the next pass.

## Automatic brightness

The Display page has a row, Auto brightness, which opens this module's screen. The Display list scrolls, five rows at a time.

| Row | A |
| --- | --- |
| Auto brightness | On or Off. On needs both readings, far enough apart |
| Dark reading | Takes the sensor's reading now: cover the sensor or go somewhere dark |
| Bright reading | Takes the reading now: the brightest light the wearer uses |

The status line shows the raw sensor value once a second. B or C goes back to Display, HOME to the launcher. The screen stays lit while it shows, and the automatic level does not move then.

The direction and range of `LIGHT_SENSE` are not known ([board services](board-services.md#power-sensing-and-rear-lights)), so the wearer's two readings set both. The bright reading may be the smaller number. Readings closer than 512 (of 65535) are refused: turning on says `Readings too close`, and a new reading that comes too close turns automatic brightness off. A reading that fails saves nothing.

### How it moves the level

| Constant | Value | Meaning |
| --- | --- | --- |
| `POLL_MS` | 2000 | One sensor reading per this, on the shell's loop |
| `SMOOTH` | 2 | Each reading moves the average a quarter of the way |
| `HYST` | 64 | A move needs the average a quarter of a step past the midpoint |
| `FAIL_MAX` | 3 | Failed readings in a row before the fallback |
| `RETRY_MS` | 10000 | The pace of readings during the fallback |
| `MIN_SPAN` | 512 | Least difference between the two readings |

The average maps linearly onto Display's five levels, 48 to 230, from the dark reading to the bright one. It never sets 0 and never goes outside those levels. It moves one level per reading, so a change from dark to bright takes about 20 s. The first reading after a pause starts the average afresh and goes straight to its level.

The level goes to the shell through `set_level()`, so every way back (the wake from the auto blank, the end of a dim, leaving recovery, the wakes from Screen off and Sleep) restores the automatic level. If something else sets the level, such as keeping a level in the brightness preview, automatic brightness sets its own again on the next pass. The level kept on the Brightness row is the fallback.

It stops, and reads nothing, while:

- the brightness preview shows,
- Display's dim has the panel at level 1,
- the panel is dark (auto blank, Screen off, Sleep) or bright (recovery, its question, USB disk mode),
- its own screen shows,
- the display failed to start.

Awake on USB, the dim and screen off times and the ten-second preview are unchanged.

**Fallback.** After three failed readings in a row, `OSError(EBUSY)` or anything else, it sets the Display level and reads every 10 s. The Display row then says `Saved lvl`. The first good reading starts it again. Turning automatic brightness off sets the Display level too.

**The ADC.** `light()` runs on core 0, in the shell's loop. `machine.ADC` on core 1, in a worker, can change the multiplexer during a reading, and the service then returns `EBUSY` instead of another channel's value. One reading every 2 s, no retry burst and the fallback keep this rare and harmless. The battery reading on the Power page is on the same loop, so the two never overlap.

## The settings

`/zeniba/device.json` ([preference file](display-settings.md#the-preference-file)), version 1 as before:

```json
{"v": 1,
 "display": {"level": 128, "dim": 0, "off": 0, "usb": true, "auto": false, "cal": null},
 "power": {"psave": false, "rear": 0}}
```

| Field | Values | Default |
| --- | --- | --- |
| `display.auto` | `true`, `false` | `false` |
| `display.cal` | `null`, or `[dark, bright]`, each `null` or 0-65535 | `null` |
| `power.psave` | `true`, `false` | `false` |
| `power.rear` | 0 Off, 1 Low, 2 High | 0 |

The two automatic brightness fields are in Display's section, so Reset display clears them with the rest. Older firmware ignores fields it does not know and keeps them on a save. A field that is not valid reads as its default.

### For later tasks (SET10)

| Call | Effect |
| --- | --- |
| `zeniba_display.reset(sh)` | Display's defaults in the file and in use: level 3/5, no dim, no screen off, awake on USB, Home motion on, automatic brightness off and both readings gone |
| `zeniba_power_page.reset(sh)` | Removes the `power` section: Wi-Fi power saving off on the radio, rear lights off |

Both raise `OSError` or `ValueError` like `zeniba_device.Section.reset()`, with the file unchanged. Reset preferences on the [System page](system-page.md#reset-preferences) calls both, and its Reset display calls the first.

## Host tests

`nix build .#checks.x86_64-linux.setup-host-tests` runs [`power.py`](../experiment/setup/test/power.py) and its mutants after the U03, Display and keyboard fixtures, on the U03 image's modules. The board stand-in sets `usb()`, `battery()` and `light()` and records `lights()`.

- page: the order in Settings, readings without a write, USB and the battery read again, nothing says charging, readings every 5 s only while it shows, Busy and Error
- page: a bad `power` section reads as the defaults
- Wi-Fi power saving: on the radio and in the file, applied again after a reboot and without a network, a failed save puts the radio back, a radio that refuses, N/A
- rear lights: Off, Low, High; off in the auto blank, recovery and while the disk screen shows; one call per change; a reboot and a gesture boot; a call that raises
- auto: off by default, no reading; both readings needed; a busy sensor; one reading per 2 s; one noisy reading; a reading just past a midpoint; one level at a time; never 0
- auto: a sensor that falls with light, a reboot, readings too close
- auto: the preview, a kept level, the dim, the auto blank, recovery and Awake on USB
- auto: three failed readings, the retry pace and the way back
- auto: off, and Reset display clearing it
- `zeniba_power_page.reset()`

[`candidate.py`](../experiment/candidate/test/candidate.py) adds a case with U04 attached: the rear lights, the automatic level and Wi-Fi power saving over Screen off, a dark screen left without a key and Sleep, and the network service after the wake. [`console.py`](../experiment/candidate/test/console.py) checks the new screens and `nix build .#ui-preview` draws them.

| Mutant | Must fail |
| --- | --- |
| the page reads the battery in the background | no battery readings off the page |
| the page reads the battery once | the page reads every 5 s while it shows |
| the percentage looks exact | an approximate percentage |
| a failed battery reading crashes the page | a reading that raises 16 shows Busy |
| Wi-Fi power saving is not applied again at boot | reapplied after a reboot |
| a failed save leaves the radio changed | a failed save puts the radio back |
| Wi-Fi power saving is saved when the radio refused it | a radio that refuses: nothing saved |
| Wi-Fi power saving defaults on | the radio keeps PM_NONE |
| the rear lights default on | the rear lights are not touched |
| the rear lights stay lit in the auto blank | the auto blank turns the rear lights off |
| the rear lights stay lit in recovery | recovery turns them off |
| the rear lights wait for the next loop pass after a stop notice | a stop notice while the disk screen shows turns them off |
| the rear lights are set on every loop pass | one lights() call per change |
| a failing lights() is logged on every pass | lights() that raises is logged once |
| auto brightness without readings | needs both readings |
| readings closer than MIN_SPAN are accepted | readings too close: auto goes off |
| auto brightness reads on every loop pass | one reading per 2 s |
| no smoothing | one noisy reading does not move the level |
| no hysteresis | a reading just past a midpoint does not move it |
| auto jumps straight to the target | bright light: up one level at a time |
| the direction is assumed | a sensor that falls with light works too |
| auto changes the preview's level | the preview keeps its level |
| auto brightens a dim | the dim stays |
| auto moves while its own screen shows | nothing moves while its own screen shows |
| auto reads while the panel is dark or bright | no readings while dark |
| a kept preview stays over auto | a kept level is the fallback; auto takes over again |
| no fallback after failures | the saved level after three failed readings |
| no recovery after the fallback | and follows the light again |
| turning auto off keeps its level | turning auto off brings the saved level back |
| Reset display keeps automatic brightness | Reset display clears auto brightness |
| a busy sensor reading is kept | a busy sensor saves nothing |
| reset() leaves Wi-Fi power saving on | both off in use |

The candidate mutants add three: the rear lights lit in Screen off and Sleep, automatic brightness running over them, and the saved Wi-Fi power saving left until after the boot's join.

### Results

From a run on the build host, 13 December 2026, on `v1/SET07-power` from `main` at `5a5fec9`. `nix build` and `nix flake check` passed.

```text
setup-host-tests, power:  143 checks, power: ok, mutants: 32 passed of 32
setup-host-tests, display: 154 checks, mutants: 38 passed of 38
candidate-host-tests:      130 checks, mutants: 21 passed of 21
console:                   337 checks, mutants: 26 passed of 26
```

| Image | Audit | Firmware partition use | Change from U01 | Static SRAM | UF2 SHA-256 |
| --- | --- | --- | --- | --- | --- |
| U03 settings | 25 checks, ok | 1,621,104 B | +28,764 B | unchanged | `6599c0d3098c26cad74c164cff345844dab91fb9decdf6b87df2539ec9b3b43e` |
| V1 candidate | 45 checks, ok | 1,626,052 B | +33,712 B | unchanged | `ce6164e089c18b5c5c5cb86ecd71e9493c68f636516f7372035ec25921f8a075` |

The audits were not relaxed: no function changed size or was added, and the candidate's growth is still the sum of the task images'.


## What still needs a badge

| Question | Status |
| --- | --- |
| The light reading's direction and range indoors, outdoors and in the dark, and whether the panel's own light reaches the sensor | Not run; the fixture sets `light()` |
| Whether 2 s, a quarter-step average and the hysteresis feel calm, and how the levels look across a room's light | Not run |
| `light()` returning `EBUSY` with a worker using `machine.ADC`, and the fallback on a real badge | Not run |
| Battery millivolts against a meter on battery and on USB, and the percentage near full and empty | Not run |
| USB presence from a charger, a computer and a power bank | Not run |
| Rear lights at Low and High: brightness, current, and off within a pass of Screen off, Sleep, the auto blank and recovery | Not run |
| The rear lights during the stop before a USB disk mode reset | Not run |
| Wi-Fi power saving applied before the boot's join and after the wake from Sleep, and its effect on the reference worker's fetches | Not run; HF10 measured the current with the setting fixed |
| The new screens legible on the panel | Not run; `ui-preview` only |
