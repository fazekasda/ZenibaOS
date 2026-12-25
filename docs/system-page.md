# System page (SET10)

SET10 adds the last page of Settings. System shows what the badge is, how much space its two volumes have and what its network is doing. It also has three resets: Reset display, Reset preferences and Forget all networks.

The page is [`zeniba_system.py`](../experiment/setup/zeniba_system.py), frozen into the U03 image and the candidate. `zeniba_prefs` attaches it on an ordinary boot as page 90, after Boot apps. Recovery and USB disk mode never run it. It needs no change to the shell, to `zeniba_wifi` or to any other page: it calls the `reset(sh)` functions that the [Display](display-settings.md), [Power](power-settings.md#for-later-tasks-set10), [Date & time](date-time.md#for-later-tasks-set10) and [Profile](profile.md#for-later-tasks-set10) pages provide, `zeniba_prefs.save_selection()` and SET03's [`forget_all()`](network-config.md#trial-joins-and-status).

No badge has shown it. Everything below comes from the host fixtures, the preview and the image audits.

## Settings with seven pages

The Settings menu now holds Wi-Fi, Display, Power, Date & time, Profile, Boot apps and System. The panel has room for exactly seven rows of ten pixels between the status line and the detail lines, so the whole menu shows at once. While a message band is up the list scrolls and keeps the selected row in view.

The launcher's Settings row used to list the page labels, which no longer fit its two detail lines and were cut at `Bo..`. It now lists a short name for each page: `Wi-Fi, display, power,` / `time, profile, boot, info`. The names come from `zeniba_prefs.SHORT`, so a page missing from an image drops out of the list. The shell and its contract are unchanged.

## The page

| Row | Right side | A |
| --- | --- | --- |
| Device | the board model, `Tufty 2350` | Shows the device facts |
| Storage | free space on the app volume, `11.8M free` | Shows both volumes |
| Network | the link: `up`, `off`, `joining`, `lost`, `failed` or `N/A` | Shows the network facts |
| Reset display | | Asks, then resets the Display page |
| Reset preferences | | Asks, then resets every page and the boot apps |
| Forget all networks | | Asks, then forgets every saved network |

UP and DOWN move and wrap, C goes back to Settings with System selected and HOME goes to the launcher. The two lines under the list say what the selected row does. A result shows in a band of up to four lines above them: blue for a result, coral for an error. Opening the page writes nothing.

### Facts

The three fact screens list one fact per line, wrapped to the panel's 26 columns. Each screen is read again and redrawn every second while it shows. When the lines do not fit, the masthead shows which ones are in view (`1-10/13`), the status line says `Up/Down: more`, and UP and DOWN scroll. B and C go back to the page and HOME goes to the launcher.

**Device** comes from `os.uname()`, which the firmware fills in at build time:

| Line | Source | On the V1 candidate |
| --- | --- | --- |
| Board | `machine` up to ` (ZenibaOS` | `Pimoroni Tufty 2350` |
| Chip | `machine` after ` with ` | `RP2350` |
| ZenibaOS | the image name inside `(ZenibaOS …)` | `V1 candidate` |
| Build | `version` up to ` on ` | `bw-1.29.0-gc-zenibaos-v1-candidate` |
| MicroPython | `release` | `1.29.0` |

The board name is the `MICROPY_HW_BOARD_NAME` each image's Nix build sets, and the build is the `MICROPY_GIT_TAG` it pins: the pinned vendor MicroPython fork and the image. Both are reproducible, because the build fixes them and does not read Git or the clock. The date that `os.uname()` adds after ` on ` is left out. It is the pinned vendor release's commit time (`SOURCE_DATE_EPOCH`, 2026-09-23), the same for every image, and would read as a build date. ZenibaOS has no release number yet, so the page shows none. To tell two builds of the same image apart, build `.#tufty2350-v1-candidate` and compare `sha256sum result/zenibaos-v1-candidate.uf2` with the current build in [V1 qualification](v1-qualification.md#current-build). The 11 December bench image (`b07fa13c…`) has no System page. Plain `nix build` makes the LED bring-up image, which has no Settings at all. A build line too long for one line breaks after a hyphen. A `uname()` that raises, returns too few fields or names no ZenibaOS image shows `unknown` or `not named`, and the screen still draws.

**Storage** shows both volumes from `zeniba_volumes` and `os.statvfs()`:

- `Apps: mounted` and `11.8 MiB free of 12.0 MiB`: the public FAT at `/system`, which USB disk mode exports. Free counts the blocks an unprivileged writer may use (`f_bavail`).
- `Settings: mounted` and its free and total: the private littlefs at `/`, which holds the boot selection and `device.json`.
- `Wi-Fi file: present`, `absent` or `unavailable`.

A volume that is not mounted shows its state and reason instead, such as `Apps: released, …` or `Apps: corrupt, …`. A `statvfs()` that fails shows `Size: storage error 5`. Sizes under 1 MiB are whole KiB, larger ones MiB with one decimal.

**Network** comes from `zeniba_wifi.status()` and the board:

- `Link: up` (or `off`, `joining`, `lost`, `failed`)
- `On lab-net (saved)`, or `(once only)` for a Join once link: the network the badge is on now. While joining or after a failure, `Target: …` instead.
- `Saved choice: lab-net` or `none`: what the next boot joins, which may differ from the live network.
- `Saved file: malformed` or `unreadable`, only when the Wi-Fi file is neither `ok` nor absent.
- `Signal: -48 dBm` and `IP: 192.168.4.20` while the link is up, `unknown` when the radio cannot tell.
- `Failed: …` with the service's hint, after a failed join.
- `Transfers: 2`: the live HTTPS transfers a change of network would end.
- `RTC: 2026-12-13 10:00 UTC`, or `RTC: not set. HTTPS fails`. TLS checks certificates against this clock.
- `Auto sync: on` or `off`, from the Date & time page.
- `CA: ca.der, 1234 B`, `CA: no ca.der. HTTPS fails` or `CA: too large, unused` for a `/system/ca.der` over the shell's 4,096 bytes. The page reads only the file's size, never its contents.

If the network module is missing, or `status()` raises or returns something that is not a dict, the screen says `Wi-Fi: unavailable` and still shows the clock and the CA. The log gets the exception's type only.

The page shows a network's name on screen, as the Wi-Fi page does, but never its key. Names outside printable ASCII are drawn with `?`.

## The three resets

Each reset first works out what it would change now. If nothing would change, or it cannot run, the page says so in its band and asks nothing:

| Refusal | Band |
| --- | --- |
| Display already at its defaults | `Display is at its defaults. Nothing changed.` (blue) |
| Every page and the boot apps at their defaults | `Every preference is at its default. Nothing changed.` (blue) |
| No saved network | `No saved networks. Nothing changed.` (blue) |
| A trial join running | `A join is running. Cancel it on the Wi-Fi page first.` (coral) |
| Wi-Fi file unreadable, or the app volume missing or in USB disk mode | `Wi-Fi file unreadable. Not changed.` / `Wi-Fi file unavailable. Not changed.` (coral) |
| No Display page or no network module in the image | `No Display page in this image.` / `No Wi-Fi settings in this image.` (coral) |

Otherwise a question opens with a coral masthead. It says what changes and what stays, and keeps the panel lit while it shows. The key strip is `A RESET` (or `A FORGET`) in coral, `B KEEP` and `C KEEP`.

- **Only a fresh A acts.** The question screen does not repeat keys, and an A delivered as a repeat is ignored. B, C and every other key go back to the page with `Kept. Nothing changed.` HOME goes to the launcher. None of them writes anything.
- **A checks again.** Before acting, A works out the change once more. If it differs from what the question showed (a page was changed, sharing was turned off, a transfer started, the link changed, a network was added over USB), the question shows the new text with `Changed since you looked. Check and press A again.` and nothing happens until the next A. If the reset has meanwhile become unnecessary or impossible, A goes back to the page with the refusal.
- **Results are exact.** A result names what was done. A failure names what was not, with the error number, and never a network name, key, address or profile value.

Every reset applies at once, without a restart.

### Reset display

`zeniba_display.reset(sh)`: brightness 3/5, no dim, no screen off, awake on USB, [Home motion](display-settings.md#home-motion) on, automatic brightness off and both light readings gone, in the file and in use. Every other setting stays. A failed write changes nothing and says `Not reset: storage error N. Nothing changed.` The Display page's own Reset display does the same.

### Reset preferences

The question lists the pages that are not at their defaults, for example `Defaults for Profile, Display, Power, Date & time, Boot apps. Apps lose the profile now.` It ends with `Kept: Wi-Fi, apps, files, clock time, ca.der. Apps keep running.`

A resets, in this order, each step on its own:

| Step | Call | What changes | What stays |
| --- | --- | --- | --- |
| Profile | `zeniba_profile.reset(sh)` | Every field empty and sharing off. The snapshots handed to running apps are emptied at once, and each app gets `EV_WEARER` 0. | |
| Display | `zeniba_display.reset(sh)` | As Reset display, automatic brightness included | |
| Power | `zeniba_power_page.reset(sh)` | Rear lights off, Wi-Fi power saving off on the radio now | |
| Date & time | `zeniba_time_page.reset(sh)` | UTC offset 0, 24h, auto sync off, no confirmation; a running time query is cancelled | The RTC and the always-on timer keep their time |
| Boot apps | `zeniba_prefs.save_selection(None, None)` | The next boot starts no foreground and no worker | Running apps keep running, with the same instances |

Nothing touches `/system/wifi.json`, the saved networks or their keys, `/system/ca.der`, `/system/apps`, other files on either volume, or a section of `device.json` that no page in this image owns. No app is stopped.

The profile goes first, so apps lose it even if a later step fails. `zeniba_profile.reset()` turns sharing off and revokes even when its write fails. A failure in one step does not stop the others. The band then names what failed, for example `NOT reset: Power (storage error 5). The rest was reset.` If every step fails with the same error it says `Nothing reset: storage error 16.` One log line names the pages done and failed. Each step is a separate atomic write of `device.json` or `selection.json`, so a power cut leaves every page either reset or not.

### Forget all networks

The question says how many networks go and what ends now, for example `Forgets 2 saved networks and passwords. 2 transfers will end. Leaves lab-net.` A malformed Wi-Fi file is described as `The Wi-Fi file is malformed. It becomes an empty list.`

A calls `zeniba_wifi.forget_all(confirm=True)`. It writes one record with no networks and no selection. If the badge is on, joining or retrying a network that was saved, every live transfer ends with `ERR_LINK`, the association is left and the link goes off. Nothing joins again by itself. A Join once link to a network that was not saved stays up. The result is `All networks forgotten.` plus `Wi-Fi is off.` and the number of transfers ended when it disconnected. Apps, their instances, other files and other settings stay.

- A trial join from the Wi-Fi page is refused, before the question and again on A. If its Join & save finished after a Forget all, it would save a network again.
- After a write that fails the band says `Not forgotten: storage error N. Nothing changed.` The link stays as it was. The message can be wrong if the flash service gave up [inside a sector write](network-config.md#what-a-successful-save-means): the public volume can then be damaged.
- If the write succeeded but leaving the network raised, the band says `Forgotten, but leaving the network failed: …`, because the file already holds no network.

The log line counts networks and transfers: `system: forgot all networks (2 saved, disconnected True, 2 transfers ended)`.

## Privacy

The page's own log lines start with `system:` and hold page names, counts and error numbers only. The fixtures check every such line and every shell event against the synthetic network names, keys, the address and a profile name. The facts screens draw a network's name and the address, which the Wi-Fi page draws too. They never draw a key, and nothing on the page reads the contents of `ca.der`.

SET09B's Date & time page used to log the network a sync asked on. This PR changes that line to name the link's source instead (`time: asking pool.ntp.org on the saved network (auto)`); see [date and time](date-time.md#sync-now). No settings page log line now carries a network name.

## Host tests

`nix build .#checks.x86_64-linux.setup-host-tests` runs [`system.py`](../experiment/setup/test/system.py) and its mutants after the Profile fixture. It runs on the U03 image's modules with every settings page attached, real packages in both slots and the shell fixtures' radio stand-in. Every frame named in the preview passes the console rules: inside the panel, at most 26 columns, no overlap and contrast of at least 4.5:1.

- menu: the launcher's summary on two uncut lines; System seventh and last; all seven rows on the menu at once; UP/DOWN keep every row in view; the page's six rows and their wrap; C and HOME; nothing written by looking
- device: board, chip, image, build and release from a V1 candidate `uname()`; the build broken at a hyphen and without the vendor date; four malformed identities that still draw; the menu's detail
- storage: free and total of both volumes against `statvfs()`; KiB and MiB; a failed `statvfs()`; a released app volume on the screen and the row
- network: live and saved apart, signal, IP, transfers, RTC, auto sync and CA; redrawn each second; the saved choice changed under a live link; a status that raises or is malformed; a join-once link; more lines than fit, scrolled to the end; a failed trial join's hint with an unset RTC and no CA; a malformed Wi-Fi file and an oversized CA
- Reset display: the coral question; B, C and HOME keep and write nothing; a held A does nothing; the panel stays lit; a fresh A resets only the display section and applies at once; at the defaults no question and no write; a change since the question; a failed write changes nothing
- Reset preferences: the question lists every page and the profile; B keeps; A removes every page's section and keeps an unknown one; boot apps none; the same running generations; level, power saving, rear lights, time and profile in use at once; no RTC write; `wifi.json`, `ca.der`, apps and files byte for byte; both apps get `EV_WEARER` 0; the foreground still takes buttons; a launch works; at the defaults no question; the next boot starts no app
- partial failures: one page that raises (the others reset, the band and the log name it, the profile revoked); a volume that refuses every write (the file whole, sharing off, the apps running); a change on A
- Forget all: the question names the count, the transfers and the link; C keeps; a new transfer since the question; A forgets, the link goes off and does not come back; then nothing to forget. Refused during a trial join, before the question and on A; an unreadable file; a released volume. A malformed file is replaced. A failed write changes nothing; a failed leave after the write is reported as partial.
- no network module: Forget all refused, the network facts say unavailable
- the log: no network name, key, address or profile value in a `system:` line or a shell event

| Mutant | Must fail |
| --- | --- |
| the page moves in the menu | System is the seventh and last page |
| the launcher's Settings summary lists the full labels (`zeniba_prefs.py`) | the launcher's Settings summary fits two lines uncut |
| the build keeps the vendor date | the release; no date |
| the board keeps the image's name | board, chip and image from the board name |
| a build name is cut in the middle of a word | broken at a hyphen |
| a uname that raises takes the screen down | a malformed identity shows 'Board: unknown' |
| free space shown as the total | the app volume's free and total |
| an unmounted app volume is read anyway | a released app volume says so |
| the saved choice shown as the live network | the saved choice apart from the live network |
| a malformed Wi-Fi file is not shown | a malformed Wi-Fi file and an oversized CA |
| the facts are not drawn again | drawn again each second |
| a status that is not a dict is used | a malformed status is unavailable too |
| an oversized CA counts as used | a malformed Wi-Fi file and an oversized CA |
| a held A confirms | a held A does not reset |
| any key confirms | B keeps every setting and writes nothing |
| A acts on what it showed without checking again | a change since the question: asks again, nothing reset |
| the question lets the panel go dark | the question keeps the panel lit |
| a reset at the defaults asks and writes | at the defaults: no question, nothing written |
| the profile is not reset | apps lose the profile at once |
| the boot apps are not reset | the boot apps are none |
| reset preferences stops the apps | running apps keep running |
| the first failure stops the rest | one failure stops none of the others |
| a partial reset is reported as done | the band names what was and was not reset |
| forget all runs during a join | a running trial join is refused before asking |
| an unreadable Wi-Fi file is not refused | an unreadable file is refused |
| the question does not count the transfers | the question: how many, what ends, which link |
| a leave that fails is reported as nothing changed | a leave that fails after the write: partial, said precisely |
| the log names the network | no network name, key, address or profile value in the log: forget |

[`candidate.py`](../experiment/candidate/test/candidate.py) adds a case with every extension attached and the reference clock and `minutely` worker running on a live link. All seven Settings rows show at once and each page opens. Reset preferences empties `device.json`, clears the boot apps and revokes the clock's profile, while both apps keep their instances and the worker keeps `zeniba_net`. Level, power saving and rear lights change at once, and `wifi.json`, apps and files stay. Forget all then takes the link down while the worker keeps running, Processes still opens, and the next boot starts no app and stays offline. Its three mutants must fail `all seven rows on the menu at once` (the System page not attached), `both apps keep running; the worker keeps zeniba_net` (Reset preferences stops the apps) and `the worker keeps running without the link` (Forget all stops the worker). [`console.py`](../experiment/candidate/test/console.py) checks the page, the network facts and both questions. `nix build .#ui-preview` and `nix build .#keyboard-preview` draw them.

## Image size

`zeniba_system` is frozen into U03 and the candidate. Measured on `v1/SET10-system` from `main` at `10ef699`, 13 December 2026:

| Image | Growth over U01 | Firmware use | Free | Over `main` |
| --- | --- | --- | --- | --- |
| U03 | +83,744 B | 1,676,084 B | 421,068 B | +10,012 B |
| Candidate | +88,676 B | 1,681,016 B | 416,136 B | +10,004 B |

The candidate stays 9,628 B under the 98,304 B growth limit and 22,920 B above the 393,216 B free floor. No limit changed. Static SRAM is unchanged from U01. See [size-budget.md](size-budget.md).

## What still needs a badge

Not run on a retail badge, and nothing was flashed. With the [V1 bench procedure](v1-bench.md):

1. Open Settings and read all seven rows, the launcher's Settings summary and each fact screen at arm's length. Check that a long network name and the build line are legible.
2. Compare Device with `os.uname()` over USB serial, and the `sha256sum` of the UF2 you flashed with the current build in [V1 qualification](v1-qualification.md#current-build). A badge running the 11 December image shows no System row.
3. Compare Storage with what a computer reports for the app volume in USB disk mode, and the settings volume's free space before and after a save.
4. With a real link up: compare Signal and IP with the access point's client list. Start an HTTPS transfer, open Forget all networks and check the count and that A ends it. Check that the radio leaves and stays off.
5. Turn on automatic brightness, rear lights, power saving, auto sync and profile sharing with both reference apps running, then run Reset preferences. Check that the backlight, rear lights and radio change at once, the apps keep running and the clock keeps its time. Restart and check that no app starts and Wi-Fi joins the saved network.
6. Pull power during Reset preferences and during Forget all networks. Check that `device.json` and `selection.json` each hold either the old or the new record. For `wifi.json`, record what happened: a cut inside a sector write can [damage the public volume](network-config.md#what-a-successful-save-means), so back up its files first.
