# Wi-Fi settings page (SET06)

SET06 adds Wi-Fi to the Settings menu as its first page. From it the wearer sees which network the badge is on and which one is saved as the choice, and can scan and join. The page also connects to, edits, forgets and turns off the saved networks. The page is [`zeniba_wifi_page.py`](../experiment/setup/zeniba_wifi_page.py). It registers itself at order 10 with [`zeniba_prefs.add_page()`](settings-files.md#adding-a-settings-page) and uses three earlier pieces:

- the [trial joins and status](network-config.md#trial-joins-and-status) of `zeniba_wifi` (SET03);
- the [scan](wifi-scan.md) of `zeniba_wifiscan` (SET05), which U01 already freezes;
- the [keyboard](keyboard.md) (SET02), frozen beside the page.

The page changes no shell, network service or power code. Wi-Fi settings live only in `/system/wifi.json`, as before.

No badge has run this. Every statement comes from the host fixtures and the image audits. [What still needs a badge](#what-still-needs-a-badge) lists the rest.

## The page

| Row | Shown when | A does |
| --- | --- | --- |
| Status, right side `up`, `off`, `joining`, `lost` or `failed` | Always, first | Nothing; the detail lines hold the facts |
| `Saved file malformed` or `unreadable` | The file is not `ok` or `absent` | Nothing; the detail line gives the reason |
| Each saved network, up to four, tagged `on` (live) or `sel` (the saved choice) | The file lists any | Opens the network's actions |
| Join a network | Always | Scans |
| Hidden network | Always | Asks for the name |
| Reconnect | A network is selected | Joins the saved choice again |
| Wi-Fi off | A network is selected or the link is not off | Asks, then turns Wi-Fi off |

The status line names what the badge is on now and its signal, such as `On lab-net` with `-48 dBm`, or `Off: not connected`, `Joining X`, `Lost X` or `Failed X` (`Failed` alone when the service no longer names a target). On the Status row the detail lines show the address and the saved choice apart: `IP 192.168.4.20, once only` and `Saved choice: lab-net`. After a failure they show the service's hint instead. UP and DOWN move and hold to repeat, A acts, C goes back to Settings and HOME to the launcher.

**A list that changed.** The rows depend on the file and the link, which can change between a frame and the next press: a link drops, a network is forgotten, the file is edited over USB. The page and a saved network's screen remember the rows they drew. A key that finds other rows does nothing, keeps the selection on the row it was on (or the nearest one in range), says `The list changed. Check and press A again.` and redraws. The step hook also redraws as soon as the rows change, so this only catches a change that lands just before the press.

**A saved network** offers Connect (Reconnect when it is live), Change password and Forget. Forget asks first, in coral. If the network is in use the question says what ends and is checked again on A. Change password is offered only for a network saved as secured. It types a new key and saves it with `edit()`. The new key is used at the next join and nothing reconnects. An open network has no password to change, and giving it one would make it a secured network that no longer joins. If the network became open while the keyboard was up (an edit over USB, say), Done changes nothing and says `Not changed: it is not saved as a secured network.`

**Wi-Fi off** is `disable()`. The file then selects no network, the radio is left and the link stays off across restarts until the wearer picks a network. Saved networks and their keys stay: the result says `Wi-Fi off. Saved networks kept.` If the file could not be written the radio is off anyway and the page says `Off now, but not saved:` with the reason. Removing every network at once is Forget all networks on the [System page](system-page.md#forget-all-networks).

## Joining

1. **Scan.** Join a network starts a scan with `zeniba_wifiscan.Scanner`. The list is strongest first, each row with `key -55` (secured) or `open -61`, and `S` in front for a network already saved with that security (`S key -48`). The status line always says `2.4 GHz only`. B scans again. When the radio is still draining a cancelled scan, the page waits up to 34 s, retrying every half second, and says `Waiting` with `An earlier scan is ending.` instead of failing. A last row, `Hidden network`, carries the count of hidden networks heard.
2. **Name.** A hidden network's name is typed on the keyboard (1 to 32 bytes). A typed name that is already saved opens that network instead.
3. **Security.** A scanned network's security is known. For a hidden one the wearer chooses `Secured: password` or `Open: no password`.
4. **Join once or Join & save.** Join once is not saved and lasts until a restart, USB disk mode or Sleep. Join & save saves the network after it connects and warns that USB and installed apps can read passwords.
5. **Storage.** For Join & save the page reads the file first. An unreadable file or a missing volume stops here with `Cannot save now:` and the reason. A malformed file asks `REPLACE FILE?` in coral before anything is typed. With four networks saved, `REPLACE WHICH?` asks which one the new network replaces, also before typing, and says the old one goes only after the new one connects.
6. **Password.** For a secured network the keyboard opens hidden, empty and with held navigation on. Done refuses an empty password (`Enter the password.`) and the WPA2 rules of [`wpa2_problem()`](keyboard.md#presets).
7. **Confirm.** If a link is up or joining, or transfers run, the page says what will end (`Leaves lab-net.`, `Stops joining X.`, `2 transfers will end.`) and asks. On A it checks again. If the link or the transfers changed, it says `Changed since you looked. Check and press A again.` and waits for another A.
8. **Join.** `join_network(ssid, key, save, replace, discard_malformed)` starts one attempt and the page follows `trial()`. B cancels while it joins, leaving Wi-Fi off. The result is one of these:

| Trial phase | The page says |
| --- | --- |
| `connected` | `Connected. Not saved: lasts until a restart, USB disk mode or Sleep.` |
| `saved` | `Connected and saved.` |
| `connected-not-saved` | `Connected, but NOT saved:` and the reason, in coral |
| `failed` | `Not connected.` and the hint, plus `Nothing saved.` for Join & save |
| `cancelled` | `Join cancelled.`, plus `Wi-Fi is off.` when the link is off |

After a failure the page offers `Try again`, which asks for the password again with the same choices (or joins again, for an open network), and `Rejoin <old network>` when another network was live before. Rejoining asks before it ends anything, like a join does. Nothing joins the old network by itself: [no fallback](network-config.md#joining-without-saving-first). An error raised before the join started (`FullError`, `MalformedError`, a save plan that fails) leads to the matching question or to `Not joined:` with the reason, which differs from a join that ran and failed.

**Leaving a join.** C (to the page) and HOME (to the launcher) leave the join screen but not the join: it goes on, and nothing cancels or changes it. The page's step hook keeps following `trial()` wherever the shell is. If the join ends while the wearer is elsewhere, the result is kept and the page shows it once in its band the next time it is drawn, `connected-not-saved` and failures included. Moving or leaving clears it. Coming back through Settings while the join still runs opens its screen, where B cancels. Only the result text is kept. The flow had dropped its key when the join started, so nothing kept holds a password.

## Names

A scanned SSID is bytes. The page joins with the exact name and shows `zeniba_wifiscan.display_name()`, which escapes a backslash and every byte outside printable ASCII as `\xNN`. Long names are clipped on their row, and the detail line shows the whole name when the row cut it. A name is joinable only if it is 1 to 32 bytes of strict UTF-8 with no control character, because `zeniba_wifi` takes the SSID as text. The page checks UTF-8 itself, since MicroPython's `decode()` accepts overlong forms, surrogates and code points above U+10FFFF. An unjoinable network stays in the list, and A on it says why and joins nothing. `saved` and the saved-network shortcut need both the same name and the same security, so an open look-alike of a saved secured network is never taken for it. Join & save of such a look-alike is refused (`Saved with the other security. Forget that one first to save this.`) because it would overwrite the saved key.

## Leaving, idle and takeover

Every way out ends what the page holds. The scan is cancelled, the keyboard buffer is zeroed and the flow drops its key. The ways out are C, HOME, another screen, a takeover by the shell, an error in a screen, Sleep, USB disk mode and a stopped network service. The page's step hook does this the first time the shell's mode is none of its screens, so it needs no hook in the shell. A scan that ends this way delivers no late result, and the next scan starts clean.

The panel stays lit (`screen.awake`) while a scan runs or waits, while the join screen waits for a result and while any of the page's questions is shown: Join, Reconnect, Rejoin, Wi-Fi off, Forget and Replace file. A join left with C or HOME no longer holds the panel. Otherwise the idle times of the [Display page](display-settings.md#idle) apply. An auto blank keeps everything: the typed text, the cursor and the flow are there after the wake press. Held UP and DOWN repeat on the page and the lists. On the keyboard, A, C, UP and DOWN repeat when held. B types once.

The page never logs an SSID or a key. Its log lines name only what happened: `wifi join started (save|once)`, `wifi join ended: ok|not connected|not saved`, `wifi join cancelled`, `wifi rejoin of the saved network`, `wifi connect to a saved network`, `wifi password changed`, `wifi network forgotten (N transfers ended)`, `wifi off (saved=…, N transfers ended)`, `wifi scan done: N networks, N hidden`, `wifi scan failed: <reason>`, `wifi scan cancelled`, and the exception type when status or a scan raises. The fixture checks every flow for keys in the log, the events and the frames, and for SSIDs in the log. Keys are never prefilled: Change password starts empty.

## Power loss

The page writes nothing itself. Saves are SET03's: `join_network(save=True)`, `edit()`, `forget_network()` and `disable()` each make one write through the [S06 save](network-config.md#saving). Do not remove the power or press RESET during a save. Power lost at the wrong moment can cost the record and every other file on the public volume, and the badge does not always offer recovery afterwards. [What a successful save means](network-config.md#what-a-successful-save-means) has the cases. At every other moment the old record or the new one is left. Join & save writes only after the new link has an address, so a failed join never changes the file. Join once never writes.

## Host tests

`nix build .#checks.x86_64-linux.setup-host-tests` runs [`wifi.py`](../experiment/setup/test/wifi.py) and [`wifi_mutants.py`](../experiment/setup/test/wifi_mutants.py) first, then the U03, display and keyboard fixtures. The Wi-Fi fixture runs the real shell, `zeniba_wifi`, `zeniba_net`, `zeniba_wifiscan`, the keyboard and the page on the U01 unix port. A radio stand-in brings links up after a delay, refuses wrong keys and can leave a network silent or without DHCP. A scan stand-in hears scrambled rows with a non-UTF-8 name, a control character and an open look-alike, and can be busy draining. Every frame is checked against the console rules: full clear, inside the panel, no overlap, contrast at least 4.5 and printable text.

| Case | What it covers |
| --- | --- |
| attach | The first page in Settings; status, saved networks and actions; C back |
| scan | Sorting, labels, the 2.4 GHz note, rescan, the radio brought up and down again, waiting through a drain, refusal while a join runs |
| scan exits | C, HOME, a takeover, another screen, an error, Hidden network and a stopped service each cancel the scan at once; no late result; the next scan works |
| names | Strict UTF-8 cases, a 32-byte name with backslashes, unjoinable rows that explain and join nothing |
| join once | The confirmation before leaving the live network, nothing written, live and saved shown apart, a true repeat join |
| join & save | The warning, the hidden password, saved only after the address |
| full | The replacement asked before typing; the old network replaced only after the new one connects |
| malformed | The file question before typing; an unreadable file refused |
| failures | Wrong password, Try again, Rejoin the old network, connected but not saved, B cancels |
| interrupt | A changed link or new transfers between the question and A |
| profiles | Connect, change password, forget, Wi-Fi off keeping the networks |
| open profile | An open saved network offers Connect and Forget only; a network that turns open under the keyboard is never given a key |
| left join | C during Join & save: the not-saved result shows once on the page. HOME during a failing join: the failure shows once on return, and nothing joins by itself. Back during a running join: its screen, B cancels |
| stale | A on the page after a network was forgotten or added, and on a saved network after it turned open: no action, the selection follows its row, the next A acts on what is shown |
| hidden | Typed name, security choice, open and secured joins |
| keyboard | Wiped on a takeover, an error and HOME; kept over an auto blank; held C repeats, held B types once |
| repeat | Held DOWN moves through the page |
| no service | The page with the network service gone |

The 30 mutants each remove one behaviour, and each must make a named check fail:

- the scan left running after a takeover or on a later screen
- busy fails instead of waiting
- the keyboard not wiped
- held navigation that does not repeat
- the panel allowed to blank while joining
- the list not sorted
- a look-alike counted as saved, or saved over the key
- a non-UTF-8 name counted as joinable
- the display name used for the join
- an empty password accepted
- Join & save that joins once
- the replacement asked after typing
- a malformed file replaced without asking
- the flow keeping the key
- the live network left without asking
- A that does not check again
- not-saved shown as a success
- no rejoin offered
- B that does not cancel
- Wi-Fi off that forgets the networks
- a log line that names the network
- Change password offered for an open network
- a password saved for a network that became open
- a join result reached while away lost, or shown every time
- a join left with C or HOME no longer followed
- back during a join opening the page, where B cannot cancel
- a key acting on rows that changed since the frame

In the candidate, [`candidate.py`](../experiment/candidate/test/candidate.py) checks the page beside every extension. A slow scan keeps the panel lit through the Display idle times. A join once to an open network is ended by Sleep, and the wake joins the saved network again. A password half typed for a scanned secured network is drawn masked (`**`, never the characters), and Sleep wipes the keyboard and drops the flow; the page then opens fresh. Two candidate mutants cover the panel staying lit and the wipe. [`console.py`](../experiment/candidate/test/console.py) draws the page, a saved network and the name keyboard for `nix build .#ui-preview`. `nix build .#keyboard-preview` draws the Wi-Fi fixture's frames, from the status page to each result.

The U03 audit freezes `zeniba_wifi_page` and `zeniba_keyboard`. The candidate audit names the page in `PAGES`, after Display and before Power, and the keyboard in `LIBS`. Measured with the Power page (SET07) beside it, the U03 image grows by 57,100 bytes over U01, all of it frozen bytecode with static SRAM unchanged, and keeps 447,712 bytes free. The candidate grows by 62,048 bytes, within 256 bytes of U02, U03 and U04 added up (62,064), and keeps 442,764 bytes free. Both are inside the [size budget](size-budget.md): 98,304 bytes of growth and at least 393,216 bytes free.

## What still needs a badge

| Question | Status |
| --- | --- |
| A real scan from the page: list order, `S key`/`open` labels and the hidden count against a phone's scan of the same air | Not run |
| Join once and Join & save to WPA2 and open access points, and the trial results with a wrong password, an access point switched off and one with no DHCP | Not run; the stand-in radio only |
| `Leaves X.` and the recheck with a real HTTPS transfer running | Not run |
| The drain wait after a cancelled scan with the real CYW43 | Not run |
| Sleep, USB disk mode and a restart each ending a join once, and the saved network back afterwards | Not run |
| Power pulled during Join & save, Change password and Wi-Fi off | Not run; power cuts are simulated in the S06 host test and in the emulator |
| Long and escaped names readable on the 160 x 120 panel at arm's length, and the keyboard's hidden password usable on the retail buttons | Not run |
