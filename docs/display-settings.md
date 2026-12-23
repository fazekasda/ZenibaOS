# Display settings and device preferences (SET01)

SET01 adds three things. The launcher has one "Settings" row, and the pages behind it register themselves ([adding a settings page](settings-files.md#adding-a-settings-page)). The first new page is Display, with the brightness and what happens when nobody presses a button. The choices are kept in a small preference file that later pages share.

No badge has run this. Every statement comes from the host fixtures and the image audit, and [what still needs a badge](#what-still-needs-a-badge) lists the rest.

## The Display page

| Row | Choices | Default |
| --- | --- | --- |
| Brightness | Five levels: 48, 96, 128, 176 and 230 of 255 | 3/5, the 128 from [HF10](v1-hardware-fixes.md#hf10--ten-hours-on-the-battery-need-less-power) |
| Dim after | Never, 15 s, 30 s, 1 min, 5 min | Never |
| Screen off | Never, 30 s, 1 min, 2 min, 5 min, 15 min | Never |
| Awake on USB | On, Off | On |
| Auto brightness | Opens SET07's screen ([power settings](power-settings.md#automatic-brightness)) | Off |
| Home motion | On, Off | On |
| Reset display | Asks, then puts the defaults back, automatic brightness off | |

UP and DOWN move, A opens or switches, C goes back to Settings and HOME to the launcher. The list shows five rows at a time and scrolls. A time is chosen from a list and saved with A. Every save is one write, and a choice that is already saved writes nothing. A save that fails says `Not saved` with the reason. The old choice then stays in the file and in use.

**Brightness.** UP and DOWN show a level at once. A keeps it. B, C and HOME put the saved level back, and so do ten seconds without a press, so a level that is too dark to read undoes itself. Each press starts the ten seconds again, and the screen counts them down. The saved level also comes back if anything else takes the screen over. Nothing is written before A.

The levels are in steps of the board's gamma curve. `zb_display_backlight()` adds a floor of an eighth of the duty, so 48 is already close to the darkest the panel can show: about 13% duty, against 18, 25, 43 and 78% for the others.

**Reset display.** A resets and any other button keeps the settings. Only this page's fields leave the file, Home motion, the automatic brightness and its two readings included. `zeniba_display.reset(sh)` does the same for Reset display and Reset preferences on the [System page](system-page.md). The boot apps, the Wi-Fi networks and the clock are not touched.

## Home motion

Home motion says whether the Home screen may move, for the graphical launcher's icon bounce. It is a choice of its own, separate from any app's motion setting, such as the one in the [Model Citizens app](citizen-app.md). It is on unless the wearer switches it off with A on its row. The launcher in this image has nothing that moves, so the switch has no visible effect until the graphical Home reads it.

The read interface is one function, which returns `True` or `False`:

```python
zeniba_display.home_motion()
```

It returns the value in use and reads no file, so a redraw may call it. A switch takes effect at once. Code outside this module, the shell included, must not depend on the module being there: images without the Settings pages have none, and recovery and USB disk mode run no settings code. Treat an absent page as the default, on:

```python
page = sys.modules.get("zeniba_display") if "zeniba_display" in sh.extensions else None
motion = page.home_motion() if page else True
```

| Case | Home motion |
| --- | --- |
| No file, or a file saved before this field | On; the file is not rewritten |
| The field is not `true` or `false` | On; `Section.reason` names it, the other fields load and the file stays |
| The file cannot be used, or no private volume | On, as every preference |
| Reset display, Reset preferences, or a boot after "Format settings volume" | On |
| A recovery boot | The saved choice stays in the file; no code reads it until an ordinary boot |

## Idle

Idle time runs from the last button press or release. Two things can happen after it, each with its own time:

- **Dim** puts the panel at level 1, or leaves it alone if the wearer's level is not above that. It never makes the panel brighter. The frame stays readable, so the press that ends the dim also does what it always does.
- **Screen off** turns the backlight off through the shell's [auto blank](launcher.md#input-idle-and-the-backlight-set00). The press that ends it only lights the panel. No app or screen receives it, HOME included. If both times are equal, or screen off is shorter, the panel goes off without a dim, and the Dim after row says so.

Neither changes anything else. The screen, an edit in progress, the last frame, a running or held app, the worker and the network stay as they were, and the shell draws nothing.

Neither happens while one of these applies, and the idle time starts from zero when it ends:

- USB power is present and Awake on USB is on. USB power is `_zeniba_board.usb()`, which does not tell a charger from a computer. Plugging in lights a panel that was off.
- Recovery, the erase confirmation or USB disk mode shows. These stay at 230.
- The brightness preview, the reset question or the delete question shows, or a deletion runs.
- A page says it is busy with `screen.awake` or `Shell.keep_awake()`.
- Screen off or Sleep from the launcher has the panel dark. They keep their own rules: any button wakes.

A boot with the recovery gesture runs no settings code. It stays lit at 230 whatever is saved.

## Which level the panel has

The wearer's level is `Shell.level`. `zeniba_display` sets it at the end of its `attach()`, before the saved apps start. With automatic brightness on, SET07 sets this level from the light sensor, and the saved Brightness is its fallback ([power settings](power-settings.md#how-it-moves-the-level)). Everything that lights the panel again asks the shell for it: leaving recovery or a refused USB disk mode, the wake from an auto blank, the end of a dim, a cancelled preview, and in `zeniba_power` the wake from Screen off, the wake from Sleep and the check in `slow_poll()` that a dark panel does not outlive its screen. `zeniba_power` sets its own 128 only if nothing has set a level, which is the case in the U04 image.

## The preference file

`/zeniba/device.json` is on the private volume beside the boot selection, and is a file of its own. The USB drive does not show it. It is not part of `zeniba_settings` (the boot apps) or of `/system/wifi.json`.

```json
{"v": 1, "display": {"level": 128, "dim": 0, "off": 0, "usb": true, "auto": false, "cal": null, "motion": true}}
```

`motion` is [Home motion](#home-motion), `true` or `false`. `dim` and `off` are seconds, 0 for never. `auto` and `cal` belong to SET07's automatic brightness ([power settings](power-settings.md#the-settings)), which also adds a `power` section. [`zeniba_device.py`](../experiment/setup/zeniba_device.py) is the only code that reads or writes the file. Each page declares one section with the default and the valid values of each field:

```python
import zeniba_device

PREFS = zeniba_device.Section("clock", {
    "seconds": (True, (True, False)),                           # one of these values
    "zone": ("UTC", lambda v: isinstance(v, str) and len(v) < 40),  # or a check
})

PREFS.load()               # in attach(); never raises and never writes
PREFS.get("zone")
PREFS.save(zone="CET")     # True if written, False if nothing changed
PREFS.reset()              # this section's defaults
```

| Case | Result |
| --- | --- |
| No file, not JSON, over 2,048 bytes, another version, unreadable, or no private volume | `load()` gives the defaults, `Section.reason` says why, and the file stays as it was |
| A field is missing, has the wrong type or is not a valid value | That field has its default, the others load |
| Sections and fields this firmware does not know | A save and a reset keep them |
| A value that is not valid, or a file over the limit | `save()` raises `ValueError` and writes nothing |
| A write fails | `save()` raises `OSError`; the file and the values in use stay, and the call can be repeated |
| The file is there but its reads fail | `save()` raises `OSError`, because other settings may be in it |
| The file is malformed or has another version | A save replaces it |

A save writes `/zeniba/device.new`, closes it and renames it over the file, as the [boot selection](volumes.md) does. Power lost at any erase or program leaves the old file or the new one. Add a field by adding it to the section. Change `VERSION` only if old firmware must not read the new file.

"Format settings volume" in recovery erases this file with the boot selection. Its confirmation names both, "boot apps, device preferences", and the result says "Boot apps and preferences erased."

## Host tests

`nix build .#checks.x86_64-linux.setup-host-tests` runs [`display.py`](../experiment/setup/test/display.py) and its mutants after U03's fixture. It covers the menu and pages that register themselves, the file with every bad content above, power lost at each operation of a save, the preview, the reset and the idle rules. [`candidate.py`](../experiment/candidate/test/candidate.py) checks the saved level with U04 attached, on every way back from a dark or bright screen. [`console.py`](../experiment/candidate/test/console.py) checks what each screen draws, and `nix build .#ui-preview` makes pictures of them.

## What still needs a badge

| Question | Status |
| --- | --- |
| Level 1 (48) lights the panel on every badge and is readable indoors. The driver's threshold varies between boards ([hardware](hardware.md)) | Not run |
| The five levels look evenly spaced | Not run |
| Current at each level. Only 128 and 230 were measured (HF10) | Not run |
| Level 5 and level 1 in sunlight and in a dark room, with the ten-second way back | Not run |
| USB power read from a charger, a computer and a power bank, and unplugging while idle | Not run; the fixture sets `usb()` |
| Dim and screen off during a real HTTPS transfer and over a running clock | Not run; the stand-in radio only |
| The saved choices after a hard reset and after a battery pull during a save | Not run; power cuts are simulated |
