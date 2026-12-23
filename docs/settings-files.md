# Settings and file browser (U03)

Two launcher rows. Row 200 "Settings" opens a menu of settings pages:
"Display" ([its own notes](display-settings.md)), "Date & time"
([its own notes](date-time.md)), which replaced U03's "Set clock" and opens
the same six-field editor in local time, "Boot apps", which chooses the
foreground and the worker a boot starts, each independently or None, and
the other pages in the table below, seven in all with "System" last. Row
220 "Files" browses the public volume read-only and deletes app packages
from `/system/apps`. U03 had Boot apps and Set clock as launcher rows 200
and 210; SET01 moved them into the menu.

The modules are frozen into the U03 image and attach on an ordinary
boot. No badge has run this image: every statement below comes from the
host fixtures and the image audit, never from hardware.

## Settings (row 200)

UP and DOWN move, held buttons repeat, and A opens a page. C goes back to
the launcher, as HOME does from here and from every page. C in a page, or B
on the first field of Set clock, comes back to the menu with that page still
selected. The lines at the bottom say what the selected page is set to. The
menu shows only pages that are in the image, so there are no rows for
things that do not exist yet. Its seven rows fit the panel at once.

The launcher's Settings row lists a short name for each page,
`zeniba_prefs.SHORT`, so all seven fit its two detail lines: `Wi-Fi,
display, power,` and `time, profile, boot, info`. A page without a short
name is listed by its label in lower case.

### Adding a settings page

A page is an extension screen plus one call. The module is frozen into the
image and has an `attach(shell)`, like a [shell
extension](launcher.md#for-later-tasks):

```python
import zeniba_prefs

def attach(sh):
    sh.add_screen("wifi", SCREEN)
    zeniba_prefs.add_page(sh, 10, "Wi-Fi", lambda sh, keys: sh.open_screen("wifi"), detail)
```

| Call | What it does |
| --- | --- |
| `zeniba_prefs.add_page(sh, order, label, action, detail="")` | Adds the row. The arguments are those of `Shell.add_row()`: A calls `action(shell, keys)`, and `detail` is a string or `detail(shell)`. Rows sort by `order`, then by registration. |
| `zeniba_prefs.back(sh)` | Opens the menu again with the page's row selected. A page calls it for C, and `sh.open_launcher("")` for HOME. |

| Order | Page | Module |
| --- | --- | --- |
| 10 | Wi-Fi | [`zeniba_wifi_page`](wifi-settings.md) |
| 20 | Display | `zeniba_display` |
| 30 | Power | `zeniba_power_page` ([power settings](power-settings.md)) |
| 40 | Date & time; Set clock only without that page | `zeniba_time_page` ([date and time](date-time.md)); `zeniba_prefs` |
| 50 | Profile | `zeniba_profile` ([profile](profile.md)) |
| 60 | Boot apps | `zeniba_prefs` |
| 70 | Citizen inbox, only in `tufty2350-ctf-badge` | `zeniba_mailbox` ([CTF mailbox](ctf-mailbox.md)) |
| 90 | System | `zeniba_system` ([system page](system-page.md)) |

`zeniba_prefs.PAGES` names these modules. At the end of its
`attach()` it has the shell attach each one that the image freezes, so a new
page with one of these names needs no change to the menu, to the shell or to
its `EXTENSIONS`. A missing one is skipped without a log line. One that
raises loses its own row, screens and hooks, and the other pages stay. A
module that is in `EXTENSIONS` after `zeniba_prefs`, such as
`zeniba_power`, can call `add_page()` from its own `attach()` too.

Only frozen modules are tried. The private volume is on the import path, and
without that rule a file there named after a reserved page would run as
system code.

To ship a page, freeze its module in `experiment/setup/default.nix` (the
U03 image, its `modules` and the fixture's sources) and in
`experiment/candidate/default.nix` (`libs`), and add its name to `FROZEN`
in the first audit and to `PAGES`, or `LIBS` for a module it imports, in the
second. The candidate's audit fails if a page is frozen that it does not
name. Store what the wearer chooses with
[`zeniba_device.Section`](display-settings.md#the-preference-file), and set
`screen.awake` while something must stay readable.

## Boot apps (in Settings)

The screen has two independent selectors, foreground and worker, plus a
Save row. Each selector lists None first, then the package ids from the
`zeniba_packages` catalog scan. A saved name the scan does not offer is
appended at the end, so the screen shows what is saved and keeping it
writes nothing. The cursor starts on the saved choice, compared without
regard to case, so a saved default in different case still shows as
saved. UP/DOWN move between rows, A and B step a choice forward and
back, and A or B on Save saves. C goes back to Settings and HOME to the
launcher, both without saving.
The saved pair stays on screen under the rows, one line for each name.

Saving goes through `zeniba_settings.save()`, the selection's only
writer, storing package ids. `/zeniba/selection.json` stays
`{foreground, worker}` and only U03 writes it. An unchanged choice
writes nothing; the screen says "Unchanged; nothing written." A new
choice applies at the next boot or `start_defaults()`; nothing here
launches or stops an app.

## Set clock (in Settings)

Since SET09B this editor opens from "Set manually" on the [Date &
time](date-time.md#set-manually) page, in local time, and B on the year
goes back to that page. `zeniba_prefs` adds its own "Set clock" row, in
UTC, only when the image has no `zeniba_time_page` or that page failed to
attach. The rest of this section holds for both.

The screen edits six fields: year, month, day, hour, minute and second.
It opens with the RTC's current time when the board reports one, or a
fresh default of 2026-01-01 00:00:00. UP/DOWN change the field under the
cursor within its range, A moves right and on the seconds sets the
clock, B moves left and on the year goes back to Settings. HOME leaves
for the launcher without setting. The key strip says `PREV` or `BACK` for
B and `EXIT` for HOME. The result is blue only when `rtc_set()` succeeded; an invalid
time, an RTC status and an `OSError` are all coral.

The year range is 2000 to 2099; the other fields are a real month day,
hour 0-23, minute and second 0-59, and `valid_time()` refuses a day the
month does not have, February included. An impossible date or time never
reaches `_zeniba_board.rtc_set()`; the refusal is shown on screen and
logged. This matters because the clock app and the TLS certificate time
checks both trust the RTC. A successful `rtc_set()` sets both the
PCF85063A and the RP2350 always-on timer that `time.time()` and TLS
read, so a clock set here works for HTTPS at once.

## Files (row 220)

Row 220 opens a read-only view of `/system`. A folder lists folders
first, then files with their sizes, the names sorted without regard to
case. Pages of 7 rows fit the 160 x 120 panel. The status line shows the
path, cut at its start when it is long, and `Page n/m`; the masthead
counts the entries. A selected name too long for its row is written out
below the list. UP/DOWN move, A opens a folder (".." goes up), C goes up, HOME
leaves. A on a file only says "Read-only"; nothing in the browser
writes.

The browser reads at most 64 entries per folder, in directory order,
before sorting. The entries shown are therefore not the first ones
alphabetically, nothing on screen says entries were dropped, and a
package beyond the 64th entry cannot be deleted from the badge.

A name that is not UTF-8 is listed with a code page 437 label, the way
the pinned FatFs stored it. Opening or deleting such a folder shows
"Name not readable"; deleting a package removes the non-UTF-8 files
inside it.

### Deleting an app

B on a folder directly under `/system/apps` opens the delete
confirmation, which lists what `affected()` reports: the slots,
generations and reasons the stop would touch. A deletes; B, C or HOME
keeps the package, and cancel writes nothing.

Each affected instance has its own line with its `#generation` at the
right edge, and a worker's owner is on up to two lines below it, so a
long name never pushes a generation out. A package that can run has a
folder name of at most 51 bytes, but B deletes any folder here, and FAT
allows 255 characters. The target gets three lines. A name that needs
more keeps its start and its end around `<...>`, which no FAT name can
contain, so two names that differ only at the end still look different.
Two names that differ only in the hidden middle do not.

`delete_package()` runs in a fixed order: refuse while `busy()`; refuse
a package nested deeper than the depth limit, `DEPTH_MAX` (8) levels,
with "Folder too deep" before anything is stopped; `busy_begin()`;
`stop_package()`; remove the folder tree; clear the saved selection keys
that name the package; `busy_end()`. Every stop goes through
`sh.stop_package()`; the task code never calls `_zeniba.stop` or
`sh.z.stop` itself.

If an app does not stop, nothing was deleted and the busy section still
closes. If the removal fails part-way, the apps are already stopped, some
files may be gone, the saved selection is kept, and the screen shows
"Delete failed: ..." with the OSError number. If saving the cleared
selection fails after a successful removal, the same failure message is
shown although the folder is gone; the busy section still closes. A read
error while checking the folder depth also shows "Delete failed: ..."
and stops nothing.

## Interfaces used

| Call | Used for |
| --- | --- |
| `add_row` | the launcher rows 200 and 220 |
| `attach_extensions` | attaching the settings pages |
| `detail`, `run_row` | a menu row's detail and action, with a failure contained |
| `add_screen` | the menu, boot, clock, files and delete screens |
| `open_screen` | opening a screen from a row or from a folder |
| `open_launcher` | leaving any screen back to the launcher |
| `affected` | listing what a delete would stop, on the confirmation |
| `stop_package` | stopping a package's instances before removal |
| `busy` | refusing a delete while the shell is busy |
| `busy_begin`/`busy_end` | holding the busy section for the whole deletion |
| `zeniba_settings.load`/`save` | reading and writing `/zeniba/selection.json` |
| `_zeniba_board.rtc`/`rtc_set` | reading the current time, setting the PCF85063A and the always-on timer |
| `zeniba_packages` catalog | the foreground and worker choice lists |

## Host tests

`nix build .#checks.x86_64-linux.setup-host-tests` runs the U03 fixture,
one case per behavior (the menu and Display have [their own
fixture](display-settings.md#host-tests)):

- attach: both modules attach and add rows 200 and 220
- boot apps: FG and WK chosen independently, None included, saved and booted
- boot apps: a saved default in different case is shown and kept when another field is saved
- set clock: the clock app draws the new time; an invalid time is refused
- files: folders, sizes and pages inside the 160 x 120 panel; nothing written
- delete: B keeps the package; files byte-identical, generations unchanged
- delete scope: B deletes only app folders directly under /system/apps
- delete: HOME and C both cancel the confirmation and keep the package
- delete: A stops what affected() lists, frees the slots, removes the folder, and the launcher keeps Files selected
- delete: refused while busy(); busy_begin() held for the whole deletion
- delete: the saved default is cleared and the next boot shows it
- delete: clearing the selection folds case, as FAT compares names
- delete: the saved worker key clears when its differently-cased package deletes
- delete: a package one folder deeper than DEPTH_MAX is refused; one exactly at the limit deletes
- delete failures: stop failure keeps files and clears busy; remove failure clears busy and allows launch
- delete failure: a read error while checking the depth shows Delete failed and stops nothing
- delete: a package holding a name that is not UTF-8 lists, deletes and clears the selection
- files: A and B on a folder whose name is not readable are refused with Name not readable

The mutants each remove one behavior and must fail a designated check:

| Mutant | Removes | Check it must fail |
| --- | --- | --- |
| Files row not registered | the `add_row` call for row 220 | rows in order |
| an invalid time reaches the RTC | the `valid_time()` guard | never reaches rtc_set |
| an unchanged choice writes anyway | the `unchanged()` guard | saving an unchanged choice writes nothing |
| the worker selector is not saved | saving the new worker | the boot log shows the saved pair |
| pages taller than the panel | `PAGE = 7` (13 instead) | inside the 160 x 120 panel |
| delete without stopping the package | the `stop_package()` call | both slots are free after the delete |
| delete not refused while busy | the `busy()` guard | refused while busy |
| deletion without busy_begin | the `busy_begin()` call | no launch can start |
| saved default not cleared | the `clear_selection()` call | the foreground key is cleared |
| B deletes .. in /system/apps | the `..` exclusion (a typo'd name) | B on .. is refused |
| a text listing of the root raises on a name that is not UTF-8 | the bytes path in `os.ilistdir()` | Files opens |
| the unreadable-name guard is off for B | the `readable` check on B | mode stays the Files screen |
| B deletes any folder under /system | the `path == APPS` scope | B on the /system folder assets is refused |
| HOME does not cancel the delete confirmation | HOME among the cancel keys | HOME cancels |
| too-deep package is not refused | the `depth_ok` refusal | Folder too deep |
| depth-walk read error not reported as Delete failed | the `try` guard around `tree_depth_ok()` | depth read error shows a Delete failed message |
| busy_end skipped on failure path | the `busy_end()` in `finally` | remove failure: busy is cleared |
| depth check one deeper than remove | the `DEPTH_MAX` bound, one level deeper | Folder too deep |
| readable always True | the UTF-8 decode result in `list_dir()` | marks the name that is not UTF-8 unreadable |
| clear_selection foreground compares exactly | the case fold on the foreground key | differently-cased saved foreground key |
| clear_selection worker compares exactly | the case fold on the worker key | the saved worker key cleared |
| stop_package failure ignored | the stop failure return | stop failure: the package folder still exists |
| the row after a delete is kept by index | `scan()` finding the selected row by its key (`zeniba_shell.py`) | keeps Files selected |

The fixtures add their modules to `shellkit.EXTRA`, because the boot
unmounts the host root and the shell cannot import a module from the
source tree later; `shellkit.boot()` imports the names in EXTRA fresh
before that.

### Results

From a run on the build host, 11 December 2026:

```
162 checks
setup: ok
mutants: 23 passed of 23
setup host tests: ok
```

The U03 follow-up added test cases only; the image figures below are unchanged because no frozen module changed.

Commit `5b5ded5` (PR #24 branch; squash-merged as `92827c8`), based on `main` at `2e41322`.

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-u03-settings` runs
[`audit.py`](../experiment/setup/audit.py) against the built image:

- identity: board name and version string;
- layout: the S02 layout tool on both images, firmware growth of at most
  96 KiB and at least 384 KiB left free ([size budget](size-budget.md));
- the frozen code is the tested source: every string constant of this
  task's modules and of `zeniba_shell.py` is in the image, and the
  module names are frozen; the image build already fails unless the
  frozen `zeniba_shell.py` is U01's byte for byte;
- no function changed size and none was added, against an empty
  allowlist, and static SRAM is U01's.

| Quantity | U01 | U03 | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,566,116 B | 1,574,484 B | +8,368 B (frozen bytecode, `.rodata` +8,360, `.text` +0) |
| Firmware partition free | | 522,668 B | |
| Static SRAM | 229,976 B | 229,976 B | 0 |

The audit passed 18 checks. For the image built on 9 December 2026 from
commit `958ceac` (PR #21 branch; squash-merged as `1135e01`), the UF2 SHA-256 was
`05b82d12b892901cad13f25fbff3907abfa8c40001d5ea5acc8432a2427c847f`
(3,149,824 bytes).

## Commands

```sh
nix build .#tufty2350-u03-settings                         # image; fails on a layout violation
nix build .#checks.x86_64-linux.setup-host-tests           # fixture cases and mutants
nix build .#checks.x86_64-linux.tufty2350-u03-settings     # artifact audit against U01
nix flake check                                            # everything
```

## What still needs a badge

| Question | Status |
| --- | --- |
| Rows and screens legible on the 160 x 120 panel | untested |
| `rtc_set()` on the real RTC, and the time surviving a reset | untested |
| Deleting a package of real size from the QSPI FAT, and how long it takes | untested |
| A real core-1 guest stopping within 3 s before the delete | untested |
| The selection surviving a reset on the littlefs volume | untested |
| A TLS connection after setting the clock | untested |
| A FAT volume written by a computer with names outside ASCII | untested |
| HOME delivered to the extension screens on the badge | untested |
| Delete/launch serialization with real core-1 timing | untested |

## Limitations

- Deletion works only for folders directly under `/system/apps`.
- The browser reads at most 64 entries per folder in directory order,
  before sorting, and shows them without any notice of what was
  dropped; a package beyond the 64th entry cannot be deleted from the
  badge.
- A delete that cannot stop an app changes nothing: no folder is
  removed and no key is cleared.
- A delete that fails part-way leaves the apps stopped and some files
  gone; the screen shows "Delete failed: ...", and the same message
  appears if saving the cleared selection fails after the folder is
  gone.
- The clock cannot be set before 2000 or after 2099.