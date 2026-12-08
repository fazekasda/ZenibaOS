# Saved network configuration (S06)

Task S06 of the [V1 plan](v1-implementation-plan.md#2-services-storage-and-recovery) stores the wearer's Wi-Fi settings in one file on the public volume and connects them to the [P07 network service](network-service.md). The file is `zeniba_volumes.WIFI_FILE`, `/system/wifi.json`, which S03 placed and which a computer edits over USB. Python code reads and writes the same file. A save that returns is on flash. A save never disturbs the running association or a transfer. An explicit reconnect applies the saved settings and ends each interrupted transfer with exactly one error.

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
2. The whole record is written to `/system/wifi.new` and the file is flushed and closed. Closing makes FatFs sync the data, the directory entry and the FAT.
3. `wifi.new` is renamed to `wifi.json`. The pinned `vfs_fat.c` first removes the old `wifi.json` and then renames, and FatFs syncs the volume after each step.
4. `wifi.json` is read back and compared with the record.

Every erase and program behind those steps is verified by the S02 flash service before it returns. When `save()` returns, the bytes are on flash: the fixtures read them through a second, independent FAT mount of the raw partition.

FAT has no atomic replace. The order above keeps a complete record on the volume at every step, provided each sector write either completes or does not start:

| Interrupted | Next boot reads |
| --- | --- |
| Before the rename | the old `wifi.json` |
| Between removing `wifi.json` and the rename | the complete `wifi.new`; the summary's `source` is `wifi.new` and its reason says so |
| After the rename | the new `wifi.json` |

The reader takes `wifi.new` only when `wifi.json` is absent. The next save commits it as `wifi.json`. A save that raises has therefore left the old record or the new one. A sector write cut half way can still damage the FAT itself, which S03 documents for any FAT write. The boot then reports the public volume `corrupt` and offers recovery, and the private boot selection still loads.

A file whose close failed stays open in MicroPython, and its finaliser retries the close at a later collection. The pinned `VfsFat` keeps its internal state across `vfs.umount()`, so that late close could write stale sectors after `release_public()` and a host's edit. When a save fails, `zeniba_wifi` runs a collection at once, while the mount that opened the file is still in place.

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
    zeniba_wifi.result(request)                   # None, then ("joining" | "off" | "refused", detail)
```

| Facade call | Effect |
| --- | --- |
| `saved()`, `reload()` | The summary, without keys |
| `save()`, `select()`, `forget()` | As above, in the calling callback |
| `reconnect()` | Queues a reconnect and returns its request number. Every transfer running when core 0 applies it ends, the caller's included. |
| `result(n)` | `None` until request `n` has been applied, then `("joining", interrupted)`, `("off", interrupted)` or `("refused", reason)` |
| `link()` | The service's link state: `off`, `joining`, `up`, `lost`, `failed` |

Which instances get the facade is U01's decision. A reconnect ends every instance's transfers, so the settings app (U03) is the natural holder; a worker that only needs network access does not need it.

## Reconnect

`zeniba_wifi.reconnect()` from system code, or `poll()` applying a guest's request, runs on core 0 where the service runs:

1. `load()` reads the file again, so a USB edit since boot counts. If the state is not `ok` or `absent`, it raises `WifiError` (a guest's request ends `refused`). The association and every transfer are left exactly as they were.
2. Every live transfer ends once. One whose owner is still the occupant of its slot ends with `ERR_LINK`, detail `LINK_RECONNECT` (5); P07's link states use 0 to 4. The service delivers that END at its next `poll()`, to the exact `(slot, generation)` that opened the transfer. One whose owner has stopped, though the service has not yet seen the notice, ends silently with `ERR_STOPPED`. Transfers already closed by their owner are left to `poll()`, which cancels them silently.
3. The association is left (`Service.leave()`).
4. With a network selected, the service is configured with its credentials and joins. The result is `("joining", n)`, where `n` is the number of transfers ended in step 2. With none selected the link goes `off` and the result is `("off", n)`.

Step 2 runs before the join on purpose. Without it a transfer would fail with `ERR_LINK` only if a `poll()` saw the link down. If the new association came up before that, the old socket would keep reading on the new network.

The P07 rules still hold afterwards. Each transfer ends exactly once (`double_end` stays 0), END is never posted to a stale generation, a replacement instance in the same slot hears nothing of its predecessor's transfers, and the service never retries. A transfer opened after the reconnect waits in `wait-link` until the new association is up and then runs normally.

## For downstream tasks

| Task | Use |
| --- | --- |
| U01 launcher and boot | `boot_read()` is already in `main.py`. After the foreground starts: `attach(svc, ca)`, `start()`. In the core 0 loop: `poll()` beside `svc.poll()`. Install `facade()` into the module cache of the instances allowed to change settings. |
| U03 settings | `facade()`: `saved()` for the list, `save()`, `select()`, `forget()`, `reconnect()` and `result()`. Show `ValueError` text as is; it never contains the key. On `OSError(ENODEV)` say the disk is in use or unavailable. |
| U04 reference worker | Nothing new: open transfers as in P07 and treat an `ERR_LINK` END as a failed attempt, retried at the next scheduled minute. |
| S05 disk mode | Nothing new. While the volume is released, saves raise `ENODEV`. A dedicated disk-mode boot never runs the reader. |

## Host tests

`nix build .#checks.x86_64-linux.netconfig-tests` builds the pinned tree's unix port, with its submodules from the reference build, in the `zeniba-netcfg` variant: the S03 storage variant (VFS, FAT, littlefs) plus sockets and the pinned mbedTLS. [`test/run.py`](../experiment/netconfig/test/run.py) then runs three fixtures against the exact S06, S03, S02 and P07 sources, using the S02 fake `rp2.Flash` with S03's power-cut, refusal and read-failure injection and the S03 harness, whose `boot()` executes the image's `_boot_fat.py`.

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
- **Power cut at every erase and program of a save**, whole and half done. Every cut save raises. The reboot writes nothing and loads the old or the new network, or, after a half-done sector write, reports the public volume corrupt and offers recovery, with the private selection still loading. Where it loads, the next save succeeds and survives another reboot.
- **Only `wifi.new`.** The reader takes it with nothing written; the next save commits `wifi.json` and removes it.

[`wifi_boot.py`](../experiment/netconfig/test/wifi_boot.py) runs the image's `main.py` after each boot with a stand-in P08 gate and a captured `print`. In every case `main.py` writes nothing, imports no network module and prints no synthetic SSID or key:

- two networks saved: the app path runs, one Wi-Fi line with counts only, the selected network held for `start()`, and no service attached;
- no file: the app path runs offline;
- a malformed file: the app path runs with the saved boot selection, and the line gives the reason only;
- the file's data unreadable: the app path runs offline with `unreadable`;
- a corrupt public volume: recovery, no app and no Wi-Fi read.

[`wifi_network.py`](../experiment/netconfig/test/wifi_network.py):

1. **Boot and start.** Network A saved earlier; the reader selects it. `start()` returns while the link is `joining`, and the badge joins A.
2. **Save during a paced response.** A worker opens a 65,536-byte paced download with a 1.5 s pause after the first chunk. In the callback that reads the first bytes, it saves network B through the facade. The save's flash operations finish and a raw mount shows `wifi.json` selecting B, all after the first bytes and before the final bytes. The transfer ends once with `ok`, 65,536 bytes and the manifest digest. The link stayed up on A at every sample, with no join and no loss.
3. **Explicit reconnect, then a fetch on B.** Another instance requests a reconnect. Nothing changes until core 0 applies it: `("joining", 0)`, then the badge is on B with one more join. A new fetch completes with the right digest over network B.
4. **Reconnect interrupts live transfers.** A foreground and a worker each hold a transfer in its paced pause on B. The foreground selects A and requests a reconnect. Core 0 applies it (`("joining", 2)`), and before the next poll the worker is stopped and replaced. The foreground gets exactly one END, `link` with detail 5, addressed to its generation. The stopped worker gets nothing and its replacement no network event. Two transfers ended with `link`, none twice. Every handle, socket and DNS entry was released at the OS level. A new transfer then completes on A.
5. **A stopped owner before the reconnect.** A worker in its paced pause is stopped and replaced, and system code reconnects before the service polls. The result counts no live transfer, the transfer ends as `stopped`, not `link`, and neither instance hears anything.
6. **Unusable settings.** With a malformed file, a guest's reconnect ends `refused` and a system `reconnect()` raises `WifiError`. The transfer running meanwhile completes, and the association stays on A with no join.
7. **Released for disk mode.** A guest's save raises `ENODEV`; the link is unchanged.
8. **Credentials matter.** Network B saved with a wrong key: the reconnect's join fails with bad authentication. Saved with the right key, the badge joins B. `select(None)` and a reconnect turn the link off.

The runner then checks the two server logs: every request the fixture announced appears exactly once on the expected network's server and never on the other, the completed ones with the manifest digest and the interrupted ones without a completion, and neither server saw a repeated request. It also scans every fixture's output and both server logs for the synthetic SSIDs and keys.

### Mutants

`run.py` builds twelve mutants, each with one safeguard removed from a copy of the sources, and requires the named fixture to fail. A pattern that no longer matches exactly once fails the run.

| Mutant | Fixture |
| --- | --- |
| `save()` returns before the rename and read-back | `wifi_storage` |
| no fallback to `wifi.new` | `wifi_storage` |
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

### Results

From the check run on the build host, 8 December 2026, on `main` at `850d0de` with this change:

```
wifi_storage: 184 checks, ok
  refused writes (k: the service refuses from the k-th operation on):
    0-3:old 4-6:new 7:no refusal, the save returned
  power cut (k: cut before the k-th erase or program, h: left half done):
    0-4:old 5-6:new (from wifi.new) 7:no cut
    0h:recovery 1h-2h:old 3h-4h:recovery 5h:new (from wifi.new) 6h:recovery 7h:no cut
wifi_boot: 24 checks, ok
wifi_network: 37 checks, ok
  server logs: 7 requests, each once on the expected network's server, 0 repeats
mutants: 12 of 12 fail their fixture
```

A save is seven sector writes on the fake, each an erase and a program. In the refusal sweep and the whole-operation cut sweep the outcome changes from the old record to the new one exactly once and is never anything else. Cuts 5 and 6 fall after the old `wifi.json` was removed and before the rename completed; the reboot finds only `wifi.new` and reads it. Four of the seven half-done cuts damage a directory or FAT sector, and S03 then reports the public volume `corrupt`.

The timeline of the network fixture in the same run, in milliseconds from its start:

```
559   link up network=A joins=1
656   first bytes of the old download (worker generation 1)
667   the worker's save of network B returns after 7 sector writes and 10 ms; a raw mount shows wifi.json selecting B
2801  the old download ends ok, 65,536 bytes, digest matches; link up on A throughout
2851  reconnect applied: joining, 0 transfers interrupted
2881  link up network=B joins=2
3907  the new download ends ok over B
4152  reconnect applied: joining, 2 transfers interrupted; the foreground's END: link, detail 5
5488  a new download ends ok over A
```

## Image audit

`nix build .#checks.x86_64-linux.tufty2350-s06-netconfig` inspects the linked image against S03 and writes `report.txt`, `memory.txt`, `layout.txt` and `picotool.txt`:

- identity: the version string, the board name and the embedded block devices, which are S03's;
- the S02 layout tool on both images, and the firmware growth;
- every frozen module name, `zeniba_wifi.py` and `zeniba_net.py` among them, and every string constant of the S06 `main.py`, `zeniba_wifi.py` and the four unchanged S03 boot modules, docstrings excluded, present in the ELF;
- every UF2 block except the RP2350-E10 block in the firmware partition, none in the public or private partition, so the image carries no Wi-Fi file and the boot reader and recovery are flashed with the firmware;
- none of the synthetic SSIDs, keys or a Wi-Fi record in the ELF, the UF2 or the link map;
- no C change: every function has S03's size and none was added, `.text`, `.data` and `.bss` are unchanged, and static SRAM is the same.

For the image built on 8 December 2026 from `main` at `850d0de` with this change, the UF2 SHA-256 was `003a89cbd84e10c27a7cdd3f7b4709d3fd5a525ccd873399c389af38db8844f9` (3,058,688 bytes), and the audit passed 47 checks. The S03 image it was compared with is unchanged at `cf2a38d16cb557edc85c1eda85a16823dea6bc170bd3a1b37265b14f96ee4475`.

| Quantity | S03 | S06 | Change |
| --- | --- | --- | --- |
| Firmware partition use | 1,522,348 B | 1,528,936 B | +6,588 B (frozen bytecode, `.rodata` +6,584) |
| Firmware partition free | | 568,216 B | |
| `.text`, `.data`, `.bss` | | | unchanged |
| Static SRAM | 229,932 B | 229,932 B | 0 |
| Symbols compared | | 12,843 | every function the same size, none added |

Rebuild and compare before any bench run; any change under `firmware/` or `experiment/` changes the digest.

## Commands

```sh
nix build .#tufty2350-s06-netconfig                       # image; fails on a layout violation
nix build .#checks.x86_64-linux.netconfig-tests           # fixtures, server-log checks and mutants
nix build .#checks.x86_64-linux.tufty2350-s06-netconfig   # artifact audit against S03
nix flake check                                           # everything
```

For a quicker loop, build the unix port once from the pinned tree with its submodules, then rerun only the fixtures:

```sh
mp=$(nix build --no-link --print-out-paths .#packages.x86_64-linux.tufty2350-reference.buildRoot)/micropython
cp -R --no-preserve=mode "$mp" /tmp/mp
cp -R experiment/netconfig/test/unix-variant /tmp/mp/ports/unix/variants/zeniba-netcfg
nix develop -c sh -c 'make -C /tmp/mp/mpy-cross && make -C /tmp/mp/ports/unix VARIANT=zeniba-netcfg'
mkdir -p /tmp/s06/src /tmp/s06/fakes /tmp/s06/test
cp experiment/netconfig/main.py experiment/netconfig/zeniba_wifi.py experiment/volumes/_boot_fat.py \
   experiment/volumes/zeniba_*.py experiment/storage/zeniba_storage.py \
   experiment/network-service/zeniba_net.py experiment/network-service/zeniba_net_device.py /tmp/s06/src/
nix develop -c python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h /tmp/s06/fakes/_zeniba_flash.py
cp experiment/storage/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
   experiment/volumes/test/fake/shadowlog.py /tmp/s06/fakes/
cp experiment/netconfig/test/*.py experiment/volumes/test/s03_harness.py /tmp/s06/test/
nix develop -c python3 -I /tmp/s06/test/run.py --upy /tmp/mp/ports/unix/build-zeniba-netcfg/micropython \
   --src /tmp/s06/src --fakes /tmp/s06/fakes --fixture tools/paced-fixture/fixture.py [--only wifi_network]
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
| Power loss during a save on real NOR | Modelled as whole and half-done operations; not observed |
| A host OS writing `wifi.json` through S05's disk mode | Modelled by a second FAT mount of the raw partition |

## Limitations

- FAT has no journal. A save cut in the middle of a sector write can corrupt the public volume, as any FAT write can (S03). The boot then offers recovery and the private settings survive.
- The trust anchor is not part of the file. The service keeps the one `attach()` passes.
- Keys are stored as plain text on a volume any host can read over USB. That matches stock Badgeware's `secrets.py`. S06 keeps them out of logs, summaries and error messages only.
- The facade is not a security boundary. A guest holding it can read the SSIDs and change the settings; a guest can also open `/system/wifi.json` directly.
- One network is joined at a time, the selected one. There is no scan and no automatic fallback to another saved network.
