# Saved network configuration (S06)

Task S06 of the [V1 plan](v1-implementation-plan.md#2-services-storage-and-recovery) stores the wearer's Wi-Fi settings in one file on the public volume and connects them to the [P07 network service](network-service.md). The file is `zeniba_volumes.WIFI_FILE`, `/system/wifi.json`, which S03 placed and which a computer edits over USB. Python code reads and writes the same file. A save that returns is on flash. A save never disturbs the running association or a transfer. An explicit reconnect applies the saved settings and ends each interrupted transfer with exactly one error. Task SET03 added the system calls for the Wi-Fi settings screen: single-attempt trial joins with unsaved credentials, profile edits, disable, forget and status ([Trial joins and status](#trial-joins-and-status)).

The code is [`experiment/netconfig/`](../experiment/netconfig): the module [`zeniba_wifi.py`](../experiment/netconfig/zeniba_wifi.py), the image's [`main.py`](../experiment/netconfig/main.py), the [audit](../experiment/netconfig/audit.py) and the [host fixtures](../experiment/netconfig/test). No badge has run the S06 image. Everything below comes from the sources, the pinned MicroPython tree and host fixtures. The radio in those fixtures is simulated (see [What the fixtures simulate](#what-the-fixtures-simulate)).

## The Wi-Fi file

```json
{
  "v": 1,
  "selected": "<ssid of the network to join, or null>",
  "networks": [
    {"ssid": "<network name>", "key": "<WPA2 passphrase>"},
    {"ssid": "<open network name>", "key": ""}
  ]
}
```

| Field | Rule |
| --- | --- |
| `v` | `1` |
| `networks` | A list of at most 4 networks. May be omitted or empty. |
| `ssid` | 1 to 32 bytes of UTF-8, no control character. Unique in the list. |
| `key` | `""` or omitted for an open network, 8 to 63 printable ASCII characters (a WPA2 passphrase), or 64 hex digits (a raw PSK). |
| `selected` | The `ssid` of a saved network, or `null` for no network. With `null` the radio stays off. |
| Size | At most 2,048 bytes |

Unknown fields are refused, at the top level and inside a network, so a misspelt `"password"` or `"selcted"` is reported instead of ignored. A UTF-8 byte order mark and CRLF line ends, as some editors write them, are accepted. FatFs matches names without regard to case, so `WIFI.JSON` written by a host is the same file.

The file is optional. Without it the badge boots offline. The firmware creates it only when the wearer saves through the API; neither the boot nor S03 writes it.

### Editing over USB

Open the badge's disk (S05), edit `wifi.json` with any text editor and eject. Ejecting reboots, and the boot reader reads the new file. If the firmware remounts the volume without a reboot (`zeniba_volumes.retry_public()`), the next `load()` or `reconnect()` reads the edit. A malformed edit leaves the badge offline and says why on the console, without quoting the file. Every other function keeps working: the boot selection loads, apps launch, recovery is available.

Saving from Python rewrites the file in the canonical form: compact JSON with only the fields above.

## Boot reader

[`main.py`](../experiment/netconfig/main.py) is the S03 `main.py` with one added call. When the public volume is usable it calls `zeniba_wifi.boot_read(print)` after loading the boot selection and before the app path, which is still the P08 lifecycle gate until U01 replaces it. The call:

- reads one file of at most 2,048 bytes, retrying a failed read up to three times;
- writes nothing and never repairs a file;
- raises no `Exception`, whatever the volume or the file holds;
- imports nothing from the network stack (`zeniba_net`, `network`, sockets, TLS) and never configures or joins;
- logs one line with counts only, never an SSID or a key.

| State | When | Logged line |
| --- | --- | --- |
| `ok` | The file is valid | `ZenibaOS: Wi-Fi settings ok, 2 networks saved, one selected (secured)` |
| `absent` | No `wifi.json` and no `wifi.new` | `ZenibaOS: Wi-Fi settings absent: no /system/wifi.json` |
| `malformed` | Not JSON, wrong version, unknown field, bad SSID or key, `selected` not saved, a repeated SSID, more than 4 networks, more than 2,048 bytes | `ZenibaOS: Wi-Fi settings malformed: wifi.json: network 2: unknown field (allowed: ssid, key)` |
| `unreadable` | Three reads failed | `ZenibaOS: Wi-Fi settings unreadable: wifi.json unreadable after 3 attempts (OSError)` |
| `unavailable` | The public volume is not mounted: released for disk mode, corrupt, unreadable | `ZenibaOS: Wi-Fi settings unavailable: public volume released` |

A corrupt or unreadable public volume sends the boot to recovery before the reader runs, exactly as in S03.

### Off the foreground startup path

The boot reader only reads. Joining is `zeniba_wifi.start()`, which configures the network service from the record the reader kept and starts a join that `Service.poll()` tracks. It returns at once. U01 calls it after the foreground app has started, so association never delays the first frame. With no network selected, `start()` does nothing and returns `False`.

U01 wiring, in order:

1. Boot as now: `_boot_fat.py`, then the recovery check, then `zeniba_settings.load()` and `zeniba_wifi.boot_read()`.
2. Start the selected worker, then the foreground.
3. Create the network service, `zeniba_wifi.attach(svc, ca_der)`, then `zeniba_wifi.start()`.
4. In the core 0 loop, call `zeniba_wifi.poll()` beside `svc.poll()`.

The S06 image runs steps 1 and the P08 gate. It does not attach or join on its own; the P08 gate still uses its bench provisioning from `/zeniba-net.json` on the private volume. Where trust anchors come from is outside S06: `attach()` takes the DER anchor that the service already needs.

## Saving

| Call | Effect |
| --- | --- |
| `save(ssid, key="", select=True)` | Adds the network or replaces the key of the saved one with that SSID, and selects it unless `select` is `False`. |
| `select(ssid)` | Selects a saved network, or `None` for no network. |
| `forget(ssid)` | Removes a saved network. Forgetting the selected one selects none. |
| `load()` | Reads the file again. Returns the summary. |
| `current()` | The summary from the last load or save |
| `selected_config()` | `{"ssid", "key"}` of the selected network, for system code |
| `describe(summary)` | The log line |

Each of the first three returns the new summary: `state`, `reason`, `source`, `selected` and `networks` as `[{"ssid", "secured"}]`. Summaries never carry a key.

They raise:

- `ValueError` for an invalid SSID or key, a fifth network or an unknown SSID. The message names the rule, never the value. Nothing is written.
- `OSError(ENODEV)` while the public volume is not mounted, which includes `released` during USB disk mode. Nothing is written.
- `OSError(EIO)` when the current file cannot be read. A save never overwrites a file it could not read. A malformed file is replaced, since saving is an explicit wearer action.
- `OSError` from the flash service or FatFs when a write fails.

### What a successful save means

1. `zeniba_volumes.require_public()` passes.
2. If `wifi.json` is absent and the current record was read from `wifi.new` (a cut save left it there), `wifi.new` is first renamed to `wifi.json`, onto a free name. This keeps that record whole before `wifi.new` is reused.
3. The whole record is written to `/system/wifi.new` and the file is flushed and closed. Closing makes FatFs sync the data, the directory entry and the FAT.
4. `wifi.new` is renamed to `wifi.json`. The pinned `vfs_fat.c` first removes the old `wifi.json` and then renames, and FatFs syncs the volume after each step.
5. `wifi.json` is read back and compared with the record.

Every erase and program behind those steps is verified by the S02 flash service before it returns. When `save()` returns, the bytes are on flash: the fixtures read them through a second, independent FAT mount of the raw partition.

FAT has no atomic replace. What a stopped save leaves depends on where it stops.

**Between two sector writes.** When every sector write either completes or does not start, the volume holds a complete record at every step. That covers a sector write the flash service refuses before its erase, a power cut between two sector writes, and any number of such failed or repeated `save()`, `select()` and `forget()` calls on the same mount before a reboot:

| Interrupted | Next boot reads |
| --- | --- |
| Before the rename | the old `wifi.json` (or, when the save started from `wifi.new` alone, the old record under either name) |
| Between removing `wifi.json` and the rename | the complete `wifi.new`; the summary's `source` is `wifi.new` and its reason says so |
| After the rename | the new `wifi.json` |

The reader takes `wifi.new` only when `wifi.json` is absent, and the next save promotes it (step 2) before writing anything else.

**Inside a sector write.** The badge replaces a 4 KiB sector with one erase and 16 page programs. After the erase the sector is empty until the programs have filled it. **Power lost in that time can cost every file on the public volume, not only the Wi-Fi record.** The erase does not have to be cut half way for this. It also happens when the erase completed and no program started. The private volume and the boot selection are not affected.

The emulator's power cut test (task E14 of the [emulator plan](emulator-implementation-plan.md)) cut one save of the V1 candidate at each of its 119 erases and programs, in three ways each, and booted the result. It found (25 December 2026):

| Sector that was being written | After the boot | Cuts out of 357 |
| --- | --- | --- |
| First sector of the root directory | The public volume is `corrupt` and the badge offers recovery. No file on it can be reached. | 28 |
| First sector of the FAT, of which there is only one copy | The volume mounts and the launcher starts, so nothing offers recovery. The old or the new record loads. The six other files of the test could not be read, and 1,339 to 2,704 of the 3,065 clusters were wrongly marked as used. | 8 |
| First sector of the FAT, at a later point | As above, but all files can be read. 86 to 2,647 clusters were wrongly marked as used, so the badge can report a full volume that is not full. | 92 |
| Any sector, all other cuts | The old or the new record and all other files. At most one cluster was lost. | 229 |

The counts hold for the test's volume, with `wifi.json` and six other files. With more files, other cuts can lose files too. They are counts of cut positions, not a probability. An erase takes much longer than a program, and the emulator does not model that. No badge has been tested.

The same gap opens without a power cut if the flash service gives up between the erase and the last program of a sector, with `EBUSY` or a failed verify ([flash service](storage.md#guarantees)). The save then raises. No test covers this case.

If it happens:

- When apps or files are missing and no recovery screen shows, do not copy or save anything to the badge. Open recovery yourself: hold C while the badge starts, or choose `Storage and recovery` in the launcher.
- Do not format at once when the files matter. First save a raw copy of the volume. Hold HOME (BOOT) and press RESET to enter BOOTSEL mode, then run `picotool save -r 0x10300000 0x10F00000 public.bin` on the computer. The file name must end in `.bin`. Keep that file, and try a repair only on a second copy of it. In a try on an emulated volume with a damaged root directory, `fsck.vfat -a` on Linux brought back the contents of the files, without their names. The image and the recovered files contain the saved networks with their keys.
- Do not run a repair on the badge's drive in USB disk mode. It writes to the only copy, and it was not tried.
- Then format the public volume in recovery, copy the files again and save the network again.

To avoid it, do not remove the power and do not press RESET while a save runs.

### A failed writer never writes again

If a save fails, the file it was writing may have failed to close. In the pinned MicroPython a failed FAT `close()` leaves the file open. Its finaliser (`__del__`, which calls the same close) retries it at whatever collection reaches it. That can be a collection on either core, a finaliser on core 0, or the soft-reset sweep (`gc_sweep_all()` in `ports/rp2/main.c`). `vfs_fat_umount()` leaves the FATFS live, so after `release_public()`, a host's edit and a remount, that late close writes the old mount's cached directory and FAT sectors over the host's data. A forced collection cannot prevent this.

The S06 image therefore carries one patch to the pinned `extmod/vfs_fat_file.c`, [`c/vfs-fat-close-invalidates.patch`](../experiment/netconfig/c/vfs-fat-close-invalidates.patch). When `f_close()` fails, the file is marked closed anyway (`fp.obj.fs = NULL`) and the error is raised once, to the caller, on the calling core. A later `close()`, finaliser or sweep then does no I/O. The Wi-Fi writer is always closed by its `with` block, so a failed save's writer is dead before `save()` raises. On the badge the block device reports errors as return codes, never by raising, so `f_close()` always returns and the clearing runs.

The patch applies to every FAT file in this image, apps' files included: a close that fails is reported and not retried. The image build fails if the patch does not apply, and the audit checks its provenance and linked code ([Image audit](#image-audit)).

Saves are serialized by one lock, so a guest on core 1 and system code on core 0 never write at the same time. Run a save in thread mode with no guest writing `wifi.json` or `wifi.new`, under the S02 [calling rules](storage.md#calling-rules-for-s03-s05-and-later-tasks). S03's volume transitions (release, retry, format) must still run with no guest using `/system`; S05 stops guests before it releases the volume.

### Saving does not disturb the network

`save()`, `select()` and `forget()` change the file and the module's cached record. They never call the service, the radio, DNS or a socket. The association, the transfers and every instance keep running on the settings they started with. The new settings take effect at the next `reconnect()` or boot.

## Guest access

Packages cannot import frozen modules ([loader](instance-loader.md)). System code hands an instance the facade instead, as P08 hands a worker its network facade:

```python
_zeniba.modules(slot)["zeniba_wifi"] = zeniba_wifi.facade()
```

Do this after the instance's `start()` has returned and before its first event, so nothing on the other core touches its module cache. A guest then uses:

```python
import zeniba_wifi

def on_save(ctx, kind, arg):
    try:
        zeniba_wifi.save(new_ssid, new_key)       # on flash when this returns
    except ValueError as e:
        show("not saved: %s" % e)                  # names the rule, never the value
    except OSError as e:
        show("not saved: storage error %d" % e.errno)
    request = zeniba_wifi.reconnect()             # asks core 0
    ...
    zeniba_wifi.result(request)                   # None while queued, then (state, interrupted, reason)
```

| Facade call | Effect |
| --- | --- |
| `saved()`, `reload()` | The summary, without keys |
| `save()`, `select()`, `forget()` | As above, in the calling callback |
| `reconnect()` | Queues a reconnect and returns its request number, 1, 2, 3 and so on. Every transfer running when core 0 applies it ends, the caller's included. |
| `result(n)` | The outcome of request `n`, below. `ValueError` for a number never handed out. |
| `link()` | The service's link state: `off`, `joining`, `up`, `lost`, `failed` |

`result(n)` returns `None` while request `n` is queued or core 0 is applying it. Core 0 publishes the outcome and advances the completed request number under the same lock. Requests issued during that operation remain pending for the next poll.

The published result is `(state, interrupted, reason)`.

| State | Meaning | `interrupted` | `reason` |
| --- | --- | --- | --- |
| `joining` | Left the old association and started joining the selected network | transfers ended with `link` | `""` |
| `off` | No network selected: left the association, radio off | as above | `""` |
| `refused` | The saved settings are not usable; nothing changed | 0 | e.g. `saved settings malformed: wifi.json: not JSON` |
| `failed` | The service or radio raised after the transfers were ended. The link is left `failed` and the service does not retry it by itself; another reconnect may be tried. | as above | e.g. `join raised OSError errno 5` |
| `expired` | The result is no longer kept | 0 | `""` |

All requests queued before core 0 next polls are served by one operation, and each of them reports that operation's result. A request never reports another operation's result. The module keeps the results of the last `HISTORY` (4) operations; an older request reports `expired`. Reasons name the step and the exception type and errno only, never an exception's message, which a radio driver could have filled with an SSID.

Which instances get the facade is U01's decision. A reconnect ends every instance's transfers, so the settings app (U03) is the natural holder; a worker that only needs network access does not need it.

## Reconnect

`zeniba_wifi.reconnect()` from system code, or `poll()` applying guests' requests, runs on core 0 where the service runs:

1. `load()` reads the file again, so a USB edit since boot counts. If the state is not `ok` or `absent`, it raises `WifiError` with `state` `refused` (a guest's request ends `refused`). The association and every transfer are left exactly as they were.
2. Every live transfer ends once. One whose owner is still the occupant of its slot ends with `ERR_LINK`, detail `LINK_RECONNECT` (5); P07's link states use 0 to 4. The service delivers that END at its next `poll()`, to the exact `(slot, generation)` that opened the transfer. One whose owner has stopped, though the service has not yet seen the notice, ends silently with `ERR_STOPPED`. Transfers already closed by their owner are left to `poll()`, which cancels them silently.
3. The association is left (`Service.leave()`).
4. With a network selected, the service is configured with its credentials and joins. The result is `("joining", n, "")`, where `n` is the number of transfers ended in step 2. With none selected the link goes `off` and the result is `("off", n, "")`.

If ending the transfers, `leave()`, `configure()` or `join()` raises, the reconnect leaves the radio again, ignoring a second error, and sets the link to `failed`. System code's `reconnect()` raises `WifiError` with `state` `failed`, the count of interrupted transfers and a redacted reason. A guest's request reports `("failed", n, reason)`. `poll()` never raises, so the core 0 loop keeps running. Transfers already ended keep their one END, which the service delivers at its next poll. A transfer that step 2 did not reach ends with `link` at the next poll because the link is not up. Another reconnect starts from that state and can succeed. Because the reconnect called `leave()`, the service does not retry this `failed` link by itself. A join that the reconnect started and that fails later on its own, for example with a wrong key or no access point, is retried by the service on its schedule ([network service](network-service.md#association)).

Step 2 runs before the join on purpose. Without it a transfer would fail with `ERR_LINK` only if a `poll()` saw the link down. If the new association came up before that, the old socket would keep reading on the new network.

The P07 rules still hold afterwards. Each transfer ends exactly once (`double_end` stays 0), END is never posted to a stale generation, a replacement instance in the same slot hears nothing of its predecessor's transfers, and the service never sends a request twice. A transfer opened after the reconnect waits in `wait-link` until the new association is up and then runs normally.

## Trial joins and status

Task SET03 adds the calls the Wi-Fi settings screen (SET06) needs. They are module functions for system code on core 0, where the shell and its extensions run. None of them is on the guest facade, and the S06 calls above keep their behaviour: `save()`, `select()` and `forget()` still change only the file, and `reconnect()` still applies the saved settings. Calls that change the network refuse with `WifiError` (state `refused`) when no service is attached or when a guest callback calls them.

### Joining without saving first

`join_network(ssid, key="", save=False, replace=None, discard_malformed=False, timeout_ms=None)` starts one join with credentials that need not be saved and returns `trial()` at once. `poll()`, which the shell already calls beside `svc.poll()`, finishes it.

1. The SSID and key are validated (`ValueError`). With `save=True` the save is planned against the current file before anything else happens. `FullError` comes when four networks are saved, the SSID is new and `replace` names none of them. `ValueError` comes when `replace` is not saved, `MalformedError` for a malformed file without `discard_malformed=True`, and `OSError` when the file cannot be read or the volume is away. Nothing has changed when any of them is raised.
2. A trial still joining is cancelled. Every live transfer ends once with `ERR_LINK`, detail `LINK_RECONNECT`, as in a reconnect, and the association is left. The service is configured with the trial's credentials and starts a single attempt, `Service.join(timeout_ms, once=True)`.
3. When the link comes up for this join, with an address:
   - **Join once** (`save=False`): the phase is `connected` and nothing is written. The badge stays on this network until the next restart, USB disk mode or Sleep, all of which build a new service that `attach()` and `start()` set up from the file. If the access point goes away meanwhile, the service joins it again on the HF11 schedule.
   - **Join & save** (`save=True`): the network is saved and selected in one write, taking `replace`'s place if that is needed. The phase is `saved`. If that write raises (the volume went away, the file changed into something malformed, a fifth network appeared), the phase is `connected-not-saved` with the reason, the link stays up on the new network and the file is unchanged.
4. When the attempt fails, times out or the port raises, the phase is `failed` with a `failure` reason. The service has left the radio and does not retry it. The trial's credentials are dropped from the service and the module, and the badge does not fall back to the saved network or any other. The wearer can reconnect explicitly.

`cancel_join()` ends a trial that is still joining: it leaves the radio, drops the credentials and turns the link `off`, with no retry and no fallback. A `reconnect()`, a later `join_network()` or `attach()` of a new service also cancels it. `trial()` returns the current or last trial: `n`, `mode` (`once` or `saved`), `ssid`, `phase` (`joining`, `connected`, `saved`, `connected-not-saved`, `failed`, `cancelled`), `failure`, `hint`, `reason` and `interrupted` (transfers its start ended). It never contains the key.

Failure reasons come from the driver's link status at the moment the join ends:

| `failure` | When | `hint` |
| --- | --- | --- |
| `rejected` | CYW43 reported bad authentication (-3) | The network refused the join. The password may be wrong. |
| `not-found` | No access point with that name (-2) | Network not found. It may be out of range or switched off. |
| `failed` | The driver reported a failure without a reason (-1) | The join failed. |
| `no-address` | Associated, but no DHCP address before the deadline (status 2) | Joined, but the network gave no address. |
| `timeout` | No answer before the deadline | No answer from the network in time. |
| `radio` | The port raised while starting the join | The radio reported an error. |

`rejected` does not prove a wrong password. The driver reports the same status for other refusals in the handshake, so the hint says only that it may be wrong.

### Changing networks while a link is up

Two driver behaviours could make a trial look successful on the old network. CYW43's `disconnect()` returns before the driver reports the link down, so `WLAN.status()` still reads 3 (up) for a moment afterwards. And lwIP keeps the netif's DHCP address across associations: on the next link-up DHCP asks the new network for the old address, and until it is refused `status()` reads 3 with the old network's address. The pinned `cyw43_tcpip_link_status()` reports 3 whenever the netif's link flag is set and its address is not zero.

Two changes guard against this:

- `zeniba_net_device.Port.leave()` releases the DHCP lease after `disconnect()` (`WLAN.ipconfig(dhcp4=False)`, which runs lwIP's `dhcp_release_and_stop()` and sets the address to 0.0.0.0) and starts DHCP again (`dhcp4=True`) for the next link-up. From then on `status()` reads 2 or less until the new network gives an address. It does this only while the radio is active, because the netif does not exist before `active(True)`.
- `Service` accepts the link as up for a join that followed a `leave()` only after the port has reported it down at least once since that join started. A link that never drops ends the attempt at its deadline. A first join that followed no `leave()`, such as the boot join, behaves as before.

A trial also requires that the join it started is the service's current one (`stats["joins"]`) and that the service is still configured for the trial's SSID. Anything else that joined in between cancels the trial instead of reporting its link.

### Editing the saved networks

| Call | Effect |
| --- | --- |
| `replace(old, ssid, key="", select=True)` | One write: `ssid` takes the place of the saved `old`, selected unless `select` is `False`. With `ssid == old` it only changes the key. |
| `edit(ssid, new_ssid=None, key=None)` | One write: renames and/or rekeys a saved network. The selection follows a rename. |
| `rekey(ssid, key)` | `edit(ssid, key=key)` |
| `forget_network(ssid)` | Forgets one network and applies it: if the service is configured for that network (up, joining or being retried), every live transfer ends, the radio is left and the link goes `off`. Returns `{"summary", "disconnected", "interrupted"}`. |
| `forget_all(confirm=False)` | Forgets every network after the wearer confirmed: `confirm` must be `True`, otherwise `ValueError` and nothing is written. If the badge is on a network that was saved, it disconnects as above. |
| `disable()` | Wi-Fi off for good: the file selects no network, then every live transfer ends, the radio is left and the link goes `off`. Returns `{"interrupted", "saved", "reason"}`. |

These refuse a malformed file with `MalformedError` (a `ValueError`), which the settings screen turns into a confirmation. `join_network(..., discard_malformed=True)` replaces the file with a record holding the new network, and `forget_all(True)` replaces it with an empty one. `forget_all()` never overwrites a file it could not read. S06's `save()`, `select()` and `forget()` still replace a malformed file without asking, so that USB-edit recovery and the facade keep working as before.

`disable()` writes only when the file selects a network. A malformed or absent file already boots offline and is left as it is. When the file cannot be read or the volume is away, the radio still goes off, `saved` is `False` and `reason` says why. Selecting `None` with `select()` and then `reconnect()` remains the S06 way to do the same in two steps.

Nothing here falls back to another saved network. After a failed trial, a forgotten live network or `disable()` the link stays `off` or `failed` until the wearer chooses a network.

### Status

`status()` returns what the settings screen shows. It never contains a key.

| Key | Meaning |
| --- | --- |
| `link` | The service's link state: `off`, `joining`, `up`, `lost`, `failed` |
| `ssid` | The network the badge is on, only while the link is `up` |
| `target` | The network being joined or retried, or whose join failed |
| `source` | Where that network came from: `saved` (`start()`, `reconnect()` or a saved trial), `once` (a Join once session or a trial that joined but did not save) or `trial` (still joining) |
| `selected` | The saved selection from the last load or save. It can differ from `ssid` during a Join once session. |
| `settings` | The file's state (`ok`, `absent`, `malformed`, ...) |
| `rssi`, `ip` | Signal in dBm (`WLAN.status("rssi")`) and the address, while `up`. `None` when the port cannot tell. |
| `transfers` | Live transfers a change of network would end (`Service.live_transfers()`), for the switching warning |
| `failure`, `hint` | While the link is `failed`: the reason and its wearer text, as in the table above |
| `power_save` | The radio power-saving setting |
| `trial` | `trial()` |

### Radio power saving

`set_power_save(on)` turns CYW43 power saving (`PM_POWERSAVE`) on or off, at once if the radio is active and at every later join. `power_save()` reads the setting. It is off by default, so every image keeps `PM_NONE` as before, which P08's measurements need. The setting lives in RAM and survives a new service through `attach()`. It is gone after a restart. The Power page (SET07) stores the wearer's choice and sets it again at every boot ([power settings](power-settings.md#wi-fi-power-saving)). [HF10](v1-hardware-fixes.md#hf10--ten-hours-on-the-battery-need-less-power) measured the gain at about 0.04 W.

## For downstream tasks

| Task | Use |
| --- | --- |
| U01 launcher and boot | `boot_read()` is already in `main.py`. After the foreground starts: `attach(svc, ca)`, `start()`. In the core 0 loop: `poll()` beside `svc.poll()`. Install `facade()` into the module cache of the instances allowed to change settings. The [U01 shell](launcher.md#boot) does the first three and installs the facade nowhere yet. |
| U03 settings | `facade()`: `saved()` for the list, `save()`, `select()`, `forget()`, `reconnect()` and `result()`. Show `ValueError` text as is; it never contains the key. On `OSError(ENODEV)` say the disk is in use or unavailable. |
| SET06 Wi-Fi screen | System code, not the facade ([Trial joins and status](#trial-joins-and-status)). Before a switch, warn when `status()["transfers"]` is not 0. Join once and Join & save are `join_network(ssid, key, save=...)`; watch `trial()` after each `poll()` and offer `cancel_join()` while it is `joining`. On `FullError` ask which network to replace and pass it as `replace`. On `MalformedError` ask before passing `discard_malformed=True`. Show `hint` for a failure and `connected-not-saved` with its reason. Show `ssid` and `selected` separately. Off is `disable()`, Forget is `forget_network()`, Forget all is `forget_all(True)` after a confirmation, edits are `edit()` and `replace()`. Power saving for the Power menu is `set_power_save()`. Show an SSID only on screen, never in the log. |
| U04 reference worker | Nothing new: open transfers as in P07 and treat an `ERR_LINK` END as a failed attempt, retried at the next scheduled minute. |
| S05 disk mode | Nothing new: S06 follows S03's contract, which [S05](usb-disk.md#s04-and-s06) keeps. In a disk-mode boot the public volume is `released`, so `boot_read()` reports `unavailable`, saves raise `ENODEV`, and the host's edit is read at the next normal boot after the eject. Before `zeniba_disk.request()` releases the volume, its `stop()` must stop the guests and close public files, which ends any save in progress. S05's `rp2.Flash` gate refuses a leaked writer's late write while the host owns the partition. The S06 close patch stops a failed writer from writing at all. The two are separate task images now; an image that combines them (U01) keeps both. |

## Host tests

`nix build .#checks.x86_64-linux.netconfig-tests` builds the pinned tree's unix port, with its submodules from the reference build, in the `zeniba-netcfg` variant: the S03 storage variant (VFS, FAT, littlefs) plus sockets and the pinned mbedTLS. It builds the port twice: once unpatched as a control, then with the image's `vfs-fat-close-invalidates.patch`. [`test/run.py`](../experiment/netconfig/test/run.py) runs five fixtures on the patched port against the exact S06, S03, S02 and P07 sources, using the S02 fake `rp2.Flash` with S03's power-cut, refusal and read-failure injection and the S03 harness, whose `boot()` executes the image's `_boot_fat.py`.

### What the fixtures simulate

| Real | Simulated |
| --- | --- |
| MicroPython 1.29 from the pinned tree, its VFS, FAT and littlefs drivers | Flash: a byte array behind the fake `rp2.Flash`, 300 µs per erase or program |
| The P07 service and badge port (`zeniba_net_device.Port`) unchanged | The CYW43 radio: a `network.WLAN` stand-in |
| Non-blocking sockets, `select` and the pinned mbedTLS with certificate verification | DNS: a `_zeniba_net` stand-in that answers for the associated network |
| Two P06 servers on loopback, logging every request | Routing: the port refuses an address that is not the associated network's |
| | The supervisor: a synchronous stand-in with generation-checked posts and stopped notices |

The two networks are synthetic identities, `zeniba-synthetic-a` and `zeniba-synthetic-b`, each with its own synthetic passphrase. The simulated radio joins only with the right key (a wrong key gives the CYW43 bad-authentication status). Network A resolves the fixture host to 127.0.0.1 and network B to 127.0.0.2, where the runner starts one P06 server each on the same port. A fetch can therefore reach only the server of the network the radio is on, and the server logs show which network carried each request.

### Fixtures

[`wifi_storage.py`](../experiment/netconfig/test/wifi_storage.py):

- **Absent.** The reader reports `absent`, writes nothing and creates no file; S03's `report()` agrees.
- **Validation.** Ten invalid SSID and key pairs raise `ValueError` with nothing written and the value not in the message.
- **A save is on flash.** After `save()` returns, a second FAT mount of the raw partition reads the new record; no `wifi.new` is left; only the public partition changed. After a reboot the reader loads it and the boot wrote nothing.
- **Several networks.** Four saved, a fifth refused, a key replaced in place, `select()` of an open network, `forget()` of the selected one, `select(None)`.
- **USB edits.** After `release_public()`, save, select and forget raise `ENODEV` and `load()` reports `unavailable`. A host rewrites the file as `WIFI.JSON` with a byte order mark and CRLF. After a remount the edit loads; after a second edit and a reboot the reader loads that one with nothing written. A Python save then replaces it.
- **Malformed.** Twelve variants: not JSON, not an object, version 2, an unknown network field, a bad key, a bad SSID, `selected` not saved, a repeated SSID, five networks, 2,100 bytes, an empty file and a misspelt top-level field. Each is `malformed` with its reason, nothing written, the file byte-identical, the boot selection loading, the public volume usable, and neither the log line nor the reason containing a synthetic SSID or key. An explicit save replaces one.
- **Unreadable.** Two failed reads are retried. With the file's data blocks failing on every read, the state is `unreadable` and a save raises without writing. When the errors clear the record loads.
- **Unavailable.** A corrupt public volume: `unavailable`, nothing written, `save()` raises `ENODEV`, the private selection loads.
- **Refused writes.** The flash service refuses every operation from the k-th on, for each k. The save raises `EIO` or `EBUSY` until no operation is refused. After a reboot the old or the new network loads, and a retry succeeds.
- **Power cut at every sector write of a save.** The fake flash replaces a sector in one step, so this fixture has no cut between the erase and the programs of a sector. The [emulator's test](#what-a-successful-save-means) has. Every cut save raises, and the reboot writes nothing. After a cut between sector writes the old or the new network loads. After a half-done (torn) sector write, recovery may be offered as well, with the private selection still loading. Where a record loads, the next save succeeds and survives another reboot.
- **Only `wifi.new`.** The reader takes it with nothing written; the next save commits `wifi.json` and removes it.
- **Failed and repeated operations starting from `wifi.new` alone.** `wifi.json` is absent and `wifi.new` holds the only record. For `save()`, `select()` and `forget()`, the service refuses every operation from the k-th on, for each k. The badge reboots, or first retries on the same mount with refusals from the j-th operation on, for each j, then reboots. After every reboot a complete record loads, the old or the new one. A call that returned is always the one that loads. A retry after the reboot completes. A power-cut sweep of a save from the same start separates whole cuts (old or new only) from half-done ones (old, new or recovery).

[`wifi_boot.py`](../experiment/netconfig/test/wifi_boot.py) runs the image's `main.py` after each boot with a stand-in P08 gate and a captured `print`. In every case `main.py` writes nothing, imports no network module and prints no synthetic SSID or key:

- two networks saved: the app path runs, one Wi-Fi line with counts only, the selected network held for `start()`, and no service attached;
- no file: the app path runs offline;
- a malformed file: the app path runs with the saved boot selection, and the line gives the reason only;
- the file's data unreadable: the app path runs offline with `unreadable`;
- a corrupt public volume: recovery, no app and no Wi-Fi read.

[`wifi_deferred_close.py`](../experiment/netconfig/test/wifi_deferred_close.py) holds on to the file object of a save whose `close()` failed. That stands in for a finaliser waiting on core 0 or for the soft-reset sweep. It sweeps every refusal point where the writer's close fails. At each one, the fixture releases the public volume as S05 does, and a host removes `wifi.new` and writes a benign sentinel `wifi.json` (an empty record) and a 4 KiB `sentinel.bin` of bytes 0 to 255. The fixture then remounts and runs the late close, which is the call the finaliser makes (`mp_stream_close`). On the patched port that close does no flash write and raises nothing. The public partition stays byte-identical, the host's files are intact, the badge reads the host's record, and a new save succeeds and survives a reboot. The same fixture runs on the unpatched control and must reproduce the hazard: there the late close writes four sectors and damages the host's files. The fake flash cannot do I/O from inside a real finaliser, because the heap is locked there, so the fixture calls `close()` itself.

[`wifi_network.py`](../experiment/netconfig/test/wifi_network.py):

1. **Boot and start.** Network A saved earlier; the reader selects it. `start()` returns while the link is `joining`, and the badge joins A.
2. **Save during a paced response.** A worker opens a 65,536-byte paced download with a 1.5 s pause after the first chunk. In the callback that reads the first bytes, it saves network B through the facade. The save's flash operations finish and a raw mount shows `wifi.json` selecting B, all after the first bytes and before the final bytes. The transfer ends once with `ok`, 65,536 bytes and the manifest digest. The link stayed up on A at every sample, with no join and no loss.
3. **Explicit reconnect, then a fetch on B.** Another instance requests a reconnect. Nothing changes until core 0 applies it: `("joining", 0, "")`, then the badge is on B with one more join. A new fetch completes with the right digest over network B.
4. **Reconnect interrupts live transfers.** A foreground and a worker each hold a transfer in its paced pause on B. The foreground selects A and requests a reconnect. Core 0 applies it (`("joining", 2, "")`), and before the next poll the worker is stopped and replaced. The foreground gets exactly one END, `link` with detail 5, addressed to its generation. The stopped worker gets nothing and its replacement no network event. Two transfers ended with `link`, none twice. Every handle, socket and DNS entry was released at the OS level. A new transfer then completes on A.
5. **A stopped owner before the reconnect.** A worker in its paced pause is stopped and replaced, and system code reconnects before the service polls. The result counts no live transfer, the transfer ends as `stopped`, not `link`, and neither instance hears anything.
6. **Unusable settings.** With a malformed file, a guest's reconnect ends `refused` and a system `reconnect()` raises `WifiError`. The transfer running meanwhile completes, and the association stays on A with no join.
7. **Released for disk mode.** A guest's save raises `ENODEV`; the link is unchanged.
8. **Credentials matter.** Network B saved with a wrong key: the reconnect's join fails with bad authentication. Saved with the right key, the badge joins B. `select(None)` and a reconnect turn the link off.
9. **Results belong to their operation.** While the simulated radio disconnects, a guest issues another request and reads the results for it and both requests in the current batch. All three are still pending. When the poll returns, both requests in the batch report `("joining", 0, "")`. The new request stays pending until the next poll. A subsequent reconnect with a malformed file reports `refused`. The fixture also checks eviction after four newer operations and `ValueError` for an unknown request number.
10. **The radio raises during a reconnect.** A worker holds a transfer in its paced pause, and the next `connect()` of the simulated radio raises `OSError(EIO)`. The worker's request reports `("failed", 1, "join raised OSError errno 5")`. Its transfer gets exactly one END (`link`, detail 5), the link is `failed`, and the core 0 loop keeps running with no END repeated. The worker's next request joins. A system `reconnect()` with the same fault raises `WifiError` with `state` `failed` and the same reason. A system retry joins, and a transfer after it completes with the right digest. Before that, with the failure moved 6 s into the past, no automatic retry joins, because the reconnect called `leave()`.

[`wifi_trial.py`](../experiment/netconfig/test/wifi_trial.py) covers [Trial joins and status](#trial-joins-and-status) with the P07 service and the badge port unchanged. Its `network.WLAN` stand-in keeps both driver behaviours described in [Changing networks while a link is up](#changing-networks-while-a-link-is-up): `status()` reads 3 for 40 ms after `disconnect()`, and the netif keeps its address into the next association unless `ipconfig(dhcp4=False)` clears it. Each network has its own address. Transfers resolve a host whose DNS answer never arrives, so they stay live until something ends them, and no server runs. In order:

1. **Status.** Before the join and on the saved network A: `ssid` A, `source` `saved`, A's address, a signal, power saving off (`PM_NONE`), and the live transfer counted.
2. **Refusals.** From a guest callback `WifiError`, with a bad key `ValueError`; nothing changed.
3. **Join once with a wrong key.** Returns at once in `joining` with the worker's transfer ended once (`link`, detail 5). It fails as `rejected` with the hint, and the credentials are gone from the service and the module. Status shows the reason, no live network and A still selected. One join attempt, the file byte-identical, and with the link's last change moved 6 s back, no retry and no join of A.
4. **Not found, timeout, no address.** An unknown network fails as `not-found`. A silent one is still joining at 250 ms and fails as `timeout` at its 300 ms deadline. One that associates without a lease fails as `no-address`. None is retried.
5. **Cancel.** `cancel_join()` during a 2 s join: `cancelled`, link `off`, no association afterwards, no retry.
6. **Join once succeeds.** From A to B: connected, `ssid` B, `source` `once`, `selected` still A, B's address and not A's, the file unchanged. After an outage the service joins B again by itself. A new service, as after Sleep, joins the saved network A.
7. **Join & save.** With a wrong key it fails and writes nothing. With the right key nothing is written before the association, then B is saved and selected with its key. With four networks saved, a fifth without `replace` raises `FullError` before any join. With `replace` the new network takes the old one's place in one save, the same number of flash operations as a plain save. With the volume released during the join the phase is `connected-not-saved` with `save raised OSError errno 19`, and the file is unchanged.
8. **Malformed file.** `join_network(save=True)`, `replace()`, `edit()` and `forget_network()` raise `MalformedError` with nothing written or joined. With `discard_malformed=True` Join & save replaces the file.
9. **Edits.** `rekey()` changes only the key. `edit()` renames and rekeys, and the selection follows. A rename onto a saved name is refused. `replace()` swaps networks. None touches the link.
10. **Forget.** Forgetting another network leaves the link up. Forgetting the live one disconnects, ends its transfer once and is not retried. `forget_all()` without confirmation writes nothing. With it, everything is forgotten and the live network disconnects. It also replaces a malformed file.
11. **Disable.** Ends the transfer, turns the link off and saves the selection as none. A later `start()` stays off. With the volume away the radio still goes off, and `saved` is `False` with the reason.
12. **Reconnect and power saving.** A reconnect cancels a running trial and joins the saved network. `set_power_save(True)` configures `PM_POWERSAVE` at once and for the next join, and `False` restores `PM_NONE`.

Every reason, hint and error message is checked for the synthetic SSIDs and keys, and the service ends with no double end and no socket or DNS request open.

The runner then checks the two server logs: every request the fixture announced appears exactly once on the expected network's server and never on the other, the completed ones with the manifest digest and the interrupted ones without a completion, and neither server saw a repeated request. It also scans every fixture's output and both server logs for the synthetic SSIDs and keys.

### Mutants

`run.py` builds twenty-three mutants, each with one safeguard removed from a copy of the sources, and requires the named fixture to fail. A pattern that no longer matches exactly once fails the run. `--jobs` runs that many fixtures and mutants at once. Every `wifi_network` run has its own pair of P06 servers.

| Mutant | Fixture |
| --- | --- |
| `save()` returns before the rename and read-back | `wifi_storage` |
| no fallback to `wifi.new` | `wifi_storage` |
| `wifi.new` reused without promoting it first | `wifi_storage` |
| the reader rewrites a malformed file | `wifi_storage` |
| a save overwrites a file it could not read | `wifi_storage` |
| validation quotes the key | `wifi_storage` |
| the boot line names the selected network | `wifi_boot` |
| `main.py` skips the boot reader | `wifi_boot` |
| a save starts a join | `wifi_network` |
| reconnect leaves live transfers for `poll()` | `wifi_network` |
| reconnect ends a stopped owner's transfer with `link` | `wifi_network` |
| reconnect applies a malformed file | `wifi_network` |
| a guest's reconnect runs inside its callback | `wifi_network` |
| `result(n)` reports the latest operation instead of request `n`'s | `wifi_network` |
| an exception from the radio escapes the reconnect's recovery | `wifi_network` |
| the service's automatic rejoin ignores `leave()` (HF11) | `wifi_network` |
| `Port.leave()` keeps the old DHCP address | `wifi_trial` |
| a failed trial leaves its credentials in the service | `wifi_trial` |
| a Join & save trial saves when the join fails | `wifi_trial` |
| forgetting the live network keeps the link | `wifi_trial` |
| `cancel_join()` leaves the join running | `wifi_trial` |
| `status()` reports the saved selection as the live network | `wifi_trial` |
| a trial keeps its key after it ends | `wifi_trial` |

The service's own SET03 rules (a failed single attempt is not retried, a stale link after `leave()` does not count, the failure reasons, power saving, `live_transfers()` and `details()`) are unit tests in the P07 suite, `SingleAttemptTests` in [`test_service.py`](../experiment/network-service/test/test_service.py). In this fixture the module also drops a failed trial's credentials, so a service that retried would have nothing to join.

The unpatched control run of `wifi_deferred_close` plays the same role for the C patch.

### Results

The host fixtures ran on 9 December 2026 at the merge of `main` at `ff2605c` (S05 merged) into S06, with the reconnect publication fix. The S03 modules include S05's `disk_owned()` and recovery changes. Without `_zeniba_disk`, as in the S06 image and its fixtures, they behave as S03 did, and every number below is unchanged from the run on `850d0de` except the network timeline.

```
wifi_storage: 483 checks, ok
  refused writes (k: the service refuses from the k-th operation on):
    0-3:old 4-6:new 7:no refusal, the save returned
  power cut (k: cut before the k-th erase or program, h: left half done):
    whole  0-4:old 5-6:new (from wifi.new) 7:no cut
    torn   0h:recovery 1h-2h:old 3h-4h:recovery 5h:new (from wifi.new) 6h:recovery 7h:no cut
  from wifi.new alone, refused from op k, then rebooted (and, per k, retried refused from op j):
    save    0-5:old 6-7:new 8:returned   (75 retry pairs, 84 reboots, every one old or new)
    select  0-5:old 6-7:new 8:returned   (75 retry pairs, 84 reboots)
    forget  0-5:old 6-7:new 8:returned   (52 retry pairs, 61 reboots)
  save from wifi.new alone, power cut:
    whole  0-5:old 6-7:new 8:no cut
    torn   0h-1h:recovery 2h-3h:old 4h-5h:recovery 6h:new 7h:recovery 8h:no cut
wifi_boot: 24 checks, ok
wifi_network: 54 checks, ok
  server logs: 9 requests, each once on the expected network's server, 0 repeats
wifi_deferred_close: 10 checks, ok
  close refused from op 0, 1, 2: the late close writes nothing, partition and host files unchanged
wifi_deferred_close control (unpatched port): ok
  close refused from op 1 and 2: the late close writes 4 sectors and damages the host's files
mutants: 15 of 15 fail their fixture
```

SET03 ran the same check on 12 December 2026 on its branch from `main` at `6f9f523`. `wifi_storage` passed 483 checks, `wifi_boot` 24, `wifi_network` 55 with 9 server-log requests, `wifi_deferred_close` 10 and its control, `wifi_trial` 82, and 23 of 23 mutants failed their fixture. The P07 unit tests, 88 with the nine `SingleAttemptTests`, passed as well.

A save is seven sector writes on the fake, each done in one step, or eight when it first promotes `wifi.new`. In every refusal sweep and every whole-operation cut sweep the outcome changes from the old record to the new one exactly once and is never anything else. Cuts 5 and 6 of a plain save fall after the old `wifi.json` was removed and before the rename completed; the reboot finds only `wifi.new` and reads it. Half-done cuts that land on a directory or FAT sector leave a volume S03 reports `corrupt`: four of seven for a plain save, five of eight from `wifi.new` alone.

The network fixture's timeline in the same run, in milliseconds from fixture startup:

```
135   link up network=A joins=1
195   first bytes of the old download (worker generation 1)
200   the worker's save of network B returns after 7 sector writes and 5 ms; a raw mount shows wifi.json selecting B
2328  the old download ends ok, 65,536 bytes, digest matches; link up on A throughout
2378  reconnect request 1 applied: joining, 0 transfers interrupted
2408  link up network=B joins=2
3351  the new download ends ok over B
3478  request 2 applied: joining, 2 transfers interrupted; the foreground's END: link, detail 5
4752  a new download ends ok over A
5302  request 3 applied: refused (malformed file); the running download ends ok at 6934
7119  requests 4 and 5 applied as one operation: joining
7151  request 7 applied: refused; requests 8-11 applied: joining
7385  request 12 applied: failed, 1 transfer interrupted, "join raised OSError errno 5"
7387  the interrupted transfer's one END: link, detail 5
7687  request 13 applied: joining; a download after it ends ok at 8687
```

A guest issues request 6 while requests 4 and 5 are being applied. All three report pending until that operation's result is published. Request 6 is then served by the next poll, which the fixture calls directly, so it has no timeline line.

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-s06-netconfig` inspects the linked image against S03 and writes `report.txt`, `memory.txt`, `layout.txt` and `picotool.txt`:

- identity: the version string, the board name and the embedded block devices, which are S03's;
- the S02 layout tool on both images, and the firmware growth;
- every frozen module name, `zeniba_wifi.py` and `zeniba_net.py` among them, and every string constant of the S06 `main.py`, `zeniba_wifi.py` and the four unchanged S03 boot modules, docstrings excluded, present in the ELF;
- every UF2 block except the RP2350-E10 block in the firmware partition, none in the public or private partition, so the image carries no Wi-Fi file and the boot reader and recovery are flashed with the firmware;
- none of the synthetic SSIDs, keys or a Wi-Fi record in the ELF, the UF2 or the link map;
- the one C change: the image ships `vfs-fat-close-invalidates.patch`, byte-identical to the repository's, and the patched `vfs_fat_file.c` it built. That file clears `fp.obj.fs` once, in the close error path. The linked `file_obj_ioctl` follows its call to `f_close()` with `movs r3, #0; str r3, [r4, #4]` on the failure branch, and S03's does not. `file_obj_ioctl` is the only function whose size changed (+8 bytes) and none was added. `.text` grows by those 8 bytes, `.data` and `.bss` are unchanged, and static SRAM is the same.

Built on 9 December 2026 from the merge of `main` at `ff2605c` into S06, the S06 UF2 is 3,062,784 bytes with SHA-256 `364ccdfdd1473e5f7aabef7a3728062a7ab850f4e6e5194c1e7bce9b789436e9`. The audit passed 48 checks against the S03 image as `main` now builds it: `7e316ba893a46aa891025911bb6730b10ca92ac951e984a82f3551072b25fe6f`, which moved with S05's changes to the S03 modules, as [volumes](volumes.md#s05-changes-to-this-module-set) records. The patch's SHA-256 is `654f5054487404046966a02e5a71cb1a10e47b00500e5a4664387e3aba04fff6`.

| Quantity | S03 | S06 | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,523,556 B | 1,530,936 B | +7,380 B (frozen bytecode, `.rodata` +7,368; the patched close, `.text` +8) |
| Firmware partition free | | 566,216 B | |
| `.data`, `.bss` | | | unchanged |
| Static SRAM | 229,932 B | 229,932 B | 0 |
| Symbols compared | | 12,853 | only `file_obj_ioctl` changed size (+8 B), none added |

Earlier builds on `850d0de`, kept for reference: the S06 UF2 at `0be9694` (PR #16 branch; squash-merged as `6728b94`) had SHA-256 `ae47b2dfffb8f715397affe31eb3d68dd16ba52d9abbc632f79df6f3133c459c`, and with the publication fix (`e1c9a61`) (PR #16 branch; squash-merged as `6728b94`) `8d348eac2dbecbb3ad13327d838ce529a9a746bbf75bc73a830a923473517883`. Both were 3,060,224 bytes and audited against S03 `cf2a38d16cb557edc85c1eda85a16823dea6bc170bd3a1b37265b14f96ee4475`.

Rebuild and compare before any bench run; any change under `firmware/` or `experiment/` changes the digest.

## Commands

```sh
nix build .#tufty2350-s06-netconfig                       # image; fails on a layout violation
nix build .#checks.x86_64-linux.netconfig-tests           # fixtures, the unpatched control, server-log checks and mutants
nix build .#checks.x86_64-linux.tufty2350-s06-netconfig   # artifact audit against S03
nix flake check                                           # everything
```

For a quicker loop, build the unix port once from the pinned tree with its submodules, then rerun only the fixtures:

```sh
mp=$(nix build --no-link --print-out-paths .#packages.x86_64-linux.tufty2350-reference.buildRoot)/micropython
cp -R --no-preserve=mode "$mp" /tmp/mp
cp -R experiment/netconfig/test/unix-variant /tmp/mp/ports/unix/variants/zeniba-netcfg
nix develop -c sh -c 'make -C /tmp/mp/mpy-cross && make -C /tmp/mp/ports/unix VARIANT=zeniba-netcfg BUILD=build-control'
patch -d /tmp/mp -p1 < experiment/netconfig/c/vfs-fat-close-invalidates.patch
nix develop -c sh -c 'make -C /tmp/mp/ports/unix VARIANT=zeniba-netcfg'
mkdir -p /tmp/s06/src /tmp/s06/fakes /tmp/s06/test
cp experiment/netconfig/main.py experiment/netconfig/zeniba_wifi.py experiment/volumes/_boot_fat.py \
   experiment/volumes/zeniba_*.py experiment/storage/zeniba_storage.py \
   experiment/network-service/zeniba_net.py experiment/network-service/zeniba_net_device.py /tmp/s06/src/
nix develop -c python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h /tmp/s06/fakes/_zeniba_flash.py
cp experiment/storage/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
   experiment/volumes/test/fake/shadowlog.py /tmp/s06/fakes/
cp experiment/netconfig/test/*.py experiment/volumes/test/s03_harness.py /tmp/s06/test/
nix develop -c python3 -I /tmp/s06/test/run.py --upy /tmp/mp/ports/unix/build-zeniba-netcfg/micropython \
   --control-upy /tmp/mp/ports/unix/build-control/micropython \
   --src /tmp/s06/src --fakes /tmp/s06/fakes --fixture tools/paced-fixture/fixture.py [--only wifi_network] [--jobs 4]
```

## Bench procedure (not run)

Run only with the maintainer's explicit approval, on a retail Tufty 2350 whose LittleFS and FAT have both been backed up, with two 2.4 GHz test networks and the P06 fixture reachable from both under the same host name. Use throwaway credentials, and remove every SSID and key from what you share.

1. Flash `zenibaos-s06-netconfig.uf2` and record its digest. Without `wifi.json` the console shows `Wi-Fi settings absent` and the P08 gate runs.
2. In disk mode (S05) or from the REPL with `zeniba_wifi.save()`, write a file selecting network A, reboot and check the `ok` line.
3. From the REPL, create the service as `zeniba_p08` does, `attach()` it with the fixture's CA, call `start()` and pump `svc.poll()` until the link is up. Start a paced download from a worker, save network B from its first-bytes callback, and check the download's digest and that the association never dropped. Then `reconnect()` and fetch again; the fixture log must show that request arriving through network B.
4. Repeat 3 with two transfers running at the reconnect and check one `link` END each.
5. Edit `wifi.json` over USB into something malformed, eject, and check the console reason and that the app path still runs.
6. Keep the console log, the digest and both fixture logs.

## What still needs a badge

| Question | Status |
| --- | --- |
| The boot reader on the RP2350 port: frozen `zeniba_wifi`, the FAT read, its time | Host fixtures and audited image; not run |
| CYW43 `disconnect()` followed at once by `connect()` to another network, and its status codes | Simulated; not run |
| A save's flash stall during a live TLS transfer on core 0 and radio servicing during it | The save is seven sector writes on the fake; the stall on real NOR is not measured |
| Power loss during a save on real NOR | Modelled as whole and half-done sector writes, and in the emulator at every erase and program of one `save()`; not observed |
| A host OS writing `wifi.json` through S05's disk mode | Modelled by a second FAT mount of the raw partition |
| The patched close on the RP2350 port, and a real finaliser or soft-reset sweep after a failed save | The patched FAT code on the pinned unix port and the audited linked instructions; not run |
| SET03: `ipconfig(dhcp4=False)` then `dhcp4=True` after `disconnect()` clears the address and the next association gets a fresh lease | Read from the pinned `network_lwip.c` and lwIP's `dhcp_release_and_stop()`; simulated; not run |
| SET03: the CYW43 status at the end of a failed join (-3 wrong key, -2 no network, 2 no lease), `WLAN.status("rssi")` and `ifconfig()` while up | Simulated; not run |
| SET03: `PM_POWERSAVE` switched on and off while associated, and its effect on transfers and current | Simulated; HF10 measured the current on a badge with the setting fixed per run |

## Limitations

- FAT has no journal. A save cut inside a sector write can make every file on the public volume unreachable, as any FAT write can (S03). The private settings survive. The boot offers recovery only when it finds the volume `corrupt`, which is not always the case. The whole-record guarantee holds only [between two sector writes](#what-a-successful-save-means).
- A failed FAT close is reported once and not retried, for every file in this image. Data that close could not write is lost, rather than written later through a stale mount.
- The trust anchor is not part of the file. The service keeps the one `attach()` passes.
- Keys are stored as plain text on a volume any host can read over USB. That matches stock Badgeware's `secrets.py`. S06 keeps them out of logs, summaries and error messages only.
- The facade is not a security boundary. A guest holding it can read the SSIDs and change the settings; a guest can also open `/system/wifi.json` directly.
- One network is joined at a time, the selected one. There is no scan and no automatic fallback to another saved network.
