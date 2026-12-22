# CTF store (CTF05)

An app cannot write files. [`zeniba_ctfstore`](../experiment/ctf/zeniba_ctfstore.py) is a shell extension that saves the settings and the scores of the [Model Citizens CTF](ctf.md) for the package `ctf`, and reads its web pages. It is frozen into the image `tufty2350-ctf-badge`, which is the V1 candidate plus this module and the [mailbox](ctf-mailbox.md). V1 does not contain it.

The [CTF interfaces](ctf-interfaces.md#frozen-services) are the contract. This page describes how the module meets it, what the tests show and what still needs a badge. The mail calls and the module `zeniba_mailbox` have [their own page](ctf-mailbox.md).

Everything here was tested on the host. Nothing has run on a badge.

## What an app gets

The `step` hook looks at both slots after every pass of the shell loop. When an instance of the package folder `ctf` has returned from `start()`, the hook puts one object into that instance's module cache and posts `EV_STORE` (`0x4230`) with 0. It does this once for each instance and repeats the post on later steps while the event queue is full. The folder name decides. A package that only calls itself `ctf` in its manifest gets nothing.

| Slot | Module | Object |
| --- | --- | --- |
| Worker | `zeniba_ctfstore` | `settings()`, `page(name)`, `save_settings(raw, token)`, `season(name)`, `award(name, rules, nick, id)`, `reset_season(name)`, `mail_append(note, contact, sub)`, `mail_limit(accept, capacity)`, `result(n)`, `controls(ticket)` |
| Foreground | `zeniba_ctfcontrols` | `ticket()` |

Both also have the constant `EV_STORE`.

```python
def on_event(ctx, kind, arg):
    if kind == 0x4230:
        import zeniba_ctfstore as store
        if arg == 0:
            store.settings()        # returns 1, the first request number
        else:
            value = store.result(arg)   # the value, or raises the error
```

### Errors

| Error | Raised by | Meaning |
| --- | --- | --- |
| `EINVAL` | The call | An argument is malformed. No request was made. |
| `EBUSY` | The call | Four requests are outstanding. A request counts until its result is taken. |
| `EINVAL` | `result(n)` | The settings file has more than 2,048 bytes or the page more than 64 KiB, or `n` is not an outstanding request |
| `EAGAIN` | `result(n)` | The request is not done. This does not occur after its event. |
| `ESTALE`, `ENOSPC`, `ENODEV` | `result(n)` | Refused before anything was written: the file changed, a limit or the volume is full, or the volume is not mounted. `ENODEV` can also mean that memory ran out: V1's `zeniba_volumes` takes a volume for absent when it finds no memory to look for it. |
| `EACCES` | `result(n)` | `mail_append` only: messages are paused, or this worker has made no `mail_limit()` yet. Nothing was written. |
| `ValueError` | `result(n)` | The season has other rules. Nothing was written. |
| `EIO` | `result(n)` | A record cannot be read or is damaged, or a write failed. After a write the old or the new record is there, so read again. |
| `MemoryError`, an `OSError` whose `errno` is `None`, or a `ValueError` without arguments | Any of them | Memory ran out. The call has queued nothing, or `result(n)` still has the result. Call again. |

Every write goes through one function that turns any `OSError` into `EIO`, so a full volume that is only noticed half way is `EIO` too. To make that rare, a save first asks for 2 free FAT clusters and an award for 8 free littlefs blocks (32 KiB). On a nearly full volume littlefs can count a block twice, and the free count that MicroPython reports then wraps to about 2^32. The check treats that as full.

The log line for a failed request names the call and the error. No log line has a nickname, a ticket, a setting or a message.

## Between the cores

The worker runs on core 1. The shell reads and writes both volumes on core 0. MicroPython has no global lock here, and the FAT and littlefs drivers have none either ([instance loader](instance-loader.md)). A lock inside the store would not help, because the shell would not take it. So the worker's calls only queue a request, and the hook does all file work on core 0, between two `run()` calls.

A request runs from start to end in one step, a 64 KiB page or a save included. If it were split, its rest could overlap the loader's reads for the next worker.

The queue has no lock. It is four pairs of lists, made before the worker sees the object. The worker writes only the first list of a pair and core 0 only the second:

| List | Fields |
| --- | --- |
| Worker | number asked, number taken, function, arguments |
| Core 0 | number done, value, errno or 0 |

Each side writes the number last. The other side looks at the number first and at the rest only when the number says that it is ready. A pair is free while asked equals taken. The arguments were checked and copied on core 1, so a list that the app changes later has no effect.

Core 0 looks for the next number and not for the lowest one. The worker may fill two pairs while the hook scans them, and the hook could then see only the newer. At most one event is ever waiting for room in the event queue, and no request runs until it is posted. A result taken before its event therefore does not lose the event.

`controls()` compares with one field that core 0 keeps. It cannot ask `_zeniba.occupant()`, because the supervisor may only be called on core 0. The field is cleared by the `notice` hook, which runs for every instance that ends, also inside a launch, where the shell runs no `step` hook. When Controls ends other than by a launch, the shell first opens the launcher, which scans the packages and draws, and only then runs the hook, so for that time the old ticket is still accepted although the slot is empty; the worst case is an admin request that the ended Controls really sent.

The heap can run out at any point, also when an award is already on flash. From the moment a request counts as run, its result is `EIO` until the work has returned, and nothing allocates between that return and the published result. The event counts as due until the supervisor has taken it. So every request gets a result and its event, and a log line that finds no memory is left out. An interrupt between a successful post and the note that it was made posts that event twice; `result(n)` is then `EINVAL` for the second.

MicroPython does not fail when there is no memory for an exception. It raises one static object that both cores share. Usually that object has no arguments, so its `errno` is `None`. If the memory suffices for the arguments but not for the exception, the object has them, and the other core can replace them, the errno included, before anybody looks. The module therefore gets hold of the static object when it loads and believes nothing that it says:

- The queue holds errnos and never an exception.
- An error that is this object, or has no known errno, is `EIO`. A file is missing only if an exception of its own says `ENOENT`.
- A failed write raises a new `EIO`. If that is the static object too, it raises one that was made when the module loaded.
- A call of the worker that is refused, and `result(n)`, check the exception they made. If it is the static object or has no arguments, they raise a `MemoryError` made beforehand, and `result(n)` leaves the pair taken.

The exceptions made beforehand are only for this case. MicroPython adds to the traceback of an exception each time it is raised and never clears it, so raising the same one for every error would use up memory.

One gap stays. When an allocation fails inside a call of the worker, MicroPython itself raises the static object there, and core 0 can overwrite it before the app looks at it. The app then sees another error than the `MemoryError`. This needs both cores to run out of memory within the same few instructions.

### When the worker stops

A Stop is answered between callbacks and never inside a call ([instance loader](instance-loader.md)). The queue holds no lock, so a stopped or failed worker leaves none behind. The object and its queue belong to one instance. When that instance is gone, the hook forgets the object with its waiting requests, and the next instance gets a new one. A request that had started has finished by then, because the hook runs it whole. This is also what happens on `quiesce()`, before a volume is formatted and before USB disk mode: both slots are empty before the volume is released, and no request runs in between.

So an award whose result the worker never saw may be on flash. After a restart, `season()` tells.

## Settings

The file is `/system/apps/ctf/settings.json` on the FAT volume, where a computer can edit it over USB. The save follows the [saved network configuration](network-config.md#what-a-successful-save-means):

1. Read the current document and compare the token. The token is a digest of the content and the name of the file it was read from.
2. Check the free space.
3. If only `settings.new` exists and it is a whole JSON object, rename it to `settings.json`. A broken `settings.new` is overwritten.
4. Write `settings.new`, close it, read it back and compare.
5. Rename it over `settings.json`. FatFs removes the old file first.
6. Read `settings.json` back and compare.

Saving a document that is already there writes nothing. The store checks the size, that the text is strict UTF-8 and that the top level is an object. The fields belong to the app.

### Power cuts

A save replaces seven sectors on the fake flash, or eight if it first renames `settings.new`. The fixture cuts the power at each of them in three ways: before the sector, half way into it, and between its erase and its program. This is a save over an existing file:

| Sector | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Holds | folder | allocation table | file data | folder | folder | allocation table | folder |
| Cut before it | old | old | old | old | old | new | new |
| Cut inside it | no promise | no promise | old | no promise | no promise | no promise | no promise |

After a cut before sector 6 or 7 only `settings.new` is there, and it is complete. The first row also holds when the flash service refuses every operation from that sector on. When it refuses a single one, the document is the old or the new one as well.

"No promise" is what any FAT write in V1 has. What the next boot showed in these runs:

- **Folder sector:** the volume mounted, but the folder `ctf` had lost its files, `worker.py` included. V1 offers no recovery in this case, because the volume itself is readable. The launcher still lists `ctf`, with the status invalid and the reason "no main.py or app.json", and starts neither part until the wearer copies the package over USB again. This differs from the Wi-Fi file, which is in the root folder, where the same cut makes the volume `corrupt`.
- **Allocation sector:** the volume mounted and the package's files were readable. The table is shared by all files, so this does not show that nothing else was hurt.

The scores were intact after every cut.

A `settings.new` left by a cut stays until the next save. If the wearer deletes only `settings.json` over USB, the store reads `settings.new`. To remove the settings, delete both.

## Scores

Each season is one file, `/zeniba/ctf/s-<season>.json`, on the private littlefs volume. It holds a CRC-32 and a JSON list with the rules and, for each player, the nickname and one number whose bits are the awards. The largest season, 64 players with 6 awards each, has 2,597 bytes in the test.

An award writes the whole record to `score.new` and renames it over the old one. littlefs does the rename in one commit, so the record is the old or the new one at every cut. The fixture checks this for the first award of a season, an award in a small and in a large season, and a reset. The rules are part of the record, so the first award stores both at once.

A record that cannot be read, has a wrong checksum or breaks a rule of the format is `EIO` for `season()` and `award()`, and is never taken for an empty one. `reset_season()` deletes it.

A failed read of the block device can make a record look absent. littlefs marks its read cache valid before it fills it, so the next lookup of any file may see an old folder or none. An award would then replace the season with a new one. The store therefore opens every file twice and believes only the second answer, because the first lookup loads the cache again. It does not use `os.stat()` for this, which hides a failed read of the time stamp. No way to such a failed read is known on the badge, where a read is a memory copy.

A listing of the folder does not report a failed read at all. It gives an entry twice or leaves one out. For the limit of 8 seasons the store therefore counts different names, and lists the folder until two scans in a row agree. After four scans without that it is `EIO`.

Season names have only `a` to `z`, `0` to `9` and `-`, and page names are one plain file name, so no argument can lead to another folder.

## How much is written

Counted on the fake flash. A sector has 4 KiB.

| Operation | Sector erases | Program calls |
| --- | --- | --- |
| Settings save | 7 | 7, each a whole sector |
| Award in a season of 64 players | 1 | 5 |
| Average of 200 awards in seasons of up to 50 players | 0.47 | 3.1 |
| Anything that changes nothing | 0 | 0 |

Core 0 does nothing else during a request, so the foreground and the buttons wait. The flash service also parks core 1 for each erase and program ([storage](storage.md)). With the 45 ms that [storage](storage.md) assumes for a typical sector erase, a save would take about a third of a second for its erases alone and an award under a tenth. This is an estimate, not a measurement. The shell logs every hook that takes longer than 20 ms as `step hook of zeniba_ctfstore took N ms`, which gives the real figure on a badge.

8 full seasons are 3,072 awards, and littlefs spreads their erases over the volume. A save always replaces the same few folder and allocation sectors, so it is meant for settings that a person changes, not for state.

## Image

`nix build .#tufty2350-ctf-badge` builds it from the candidate's sources with three changes: the board name and version string, the two frozen modules `zeniba_ctfstore` and `zeniba_mailbox`, and their names at the end of the shell's `EXTENSIONS`. The build fails if the shell differs from `zeniba_shell.py` in anything else.

| | V1 candidate | CTF badge | Change |
| --- | --- | --- | --- |
| Firmware use | 1,681,376 B | 1,697,336 B | +15,960 B |
| Growth over U01 | +88,660 B | +104,620 B | no limit |
| Free in the partition | 415,776 B | 399,816 B | minimum 393,216 B |
| Static SRAM | 232,472 B | 232,472 B | 0 |

This image has one size limit, the floor of 393,216 B free in the firmware partition ([size budget](size-budget.md#the-ctf-badge-image)). The image is 6,600 B above it. The mailbox, both sides of it, costs 8,788 B of the growth.

The audit `tufty2350-ctf-badge` checks this limit, the S02 layout, that no function was added or changed in size, that the two modules are the only new ones, and that the V1 candidate's UF2 is still the one in the [V1 qualification](v1-qualification.md#current-build).

## Tests

`nix build .#checks.x86_64-linux.ctf-store-tests` runs ten fixtures and a set of planted defects for each. Four of them test the [mailbox](ctf-mailbox.md#tests). Every defect must make its fixture fail with the check it was written for.

| Fixture | Shows |
| --- | --- |
| [`store.py`](../experiment/ctf/test/store.py) | Every call with good, malformed, stale, oversized, unreadable and missing input, full tables, full volumes, unavailable volumes, damaged records, writes that are lost, short or damaged without an error, reboots, the queue, memory that runs out during and after the work, and a stop before and after a request ran. One failed read at every read of an award, and of another lookup before an award or a reset, also with 7 and 8 seasons stored. Real FAT and littlefs drivers on the fake flash. |
| [`cuts.py`](../experiment/ctf/test/cuts.py) | Power cuts and refused operations at every write of a save, an award and a reset |
| [`handover.py`](../experiment/ctf/test/handover.py) | The real shell with every V1 extension and real packages in both slots: who gets what, the ticket over the end of either part, a full event queue, a stop, `quiesce()`, USB disk mode and a worker that fails |
| [`threads.py`](../experiment/ctf/test/threads.py) | The queue alone. At every single access to one of its fields by one side, the work of the other side is run: 5,535 interleavings with one switch each. Then up to 3,000 requests between two real threads on a MicroPython port without a global lock. |
| [`nomem.py`](../experiment/ctf/test/nomem.py) | The queue on a MicroPython port that, like the badge, has no static buffer for the arguments of an exception: errors raised with the heap locked, on either side, and errors in the static object that the other core has overwritten |
| [`memory.py`](../experiment/ctf/test/memory.py) | On the same port, every single allocation of an award, a season reset and a settings save fails, alone or with all later ones, from the worker's call to its result: about 1,900 runs. Each leaves the old or the new record, one event and a queue that goes on, and the call then succeeds when it is made again. |

The image audit first runs [`size_budget.py`](../experiment/ctf/test/size_budget.py): a growth over 96 KiB passes, one byte below the floor fails, and the V1 candidate's audit still refuses that growth.

`threads.py` tests the logic of the queue and not the badge's memory system. The threads run on the build host's processor, whose memory order is stricter than the Arm architecture requires.

## Open on a badge

- How long core 0 stands still for a save, an award and a 64 KiB page
- The queue on the two Cortex-M33 cores, with an app that sends requests while the foreground draws
- A real power cut during a save and during an award
- Whether an award during a transfer or a hotspot game disturbs the network
