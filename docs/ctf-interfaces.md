# CTF interfaces and tasks

This page fixes what the parts of the [Model Citizens CTF](ctf.md) agree on, so they can be built and reviewed separately. A task that needs a different interface changes this page in the same pull request. Nothing here has run on a badge.

## Parts

| Part | Where | Runs on |
| --- | --- | --- |
| Phone round rules | `apps/ctf/rounds.py` | Worker, core 1 |
| Live round rules | `apps/ctf/ranges.py`, `relay.py`, `zones.py`, with [their contract](ctf-live-rounds.md) | Worker |
| Phone round page | `apps/ctf/www/` | A phone browser. `index.html` is the static HTTPS site and `badge.html` the badge's own page. |
| Settings schema | `apps/ctf/settings.py` | Worker |
| Sessions, awards and ranking | `apps/ctf/game.py` | Worker |
| Service `ctf` | `apps/ctf/worker.py`, with the badge's network and web server in `apps/ctf/web.py` | Worker, independent, started at boot or with B in the launcher |
| CTF Controls | `apps/ctf/main.py` | Foreground, core 0 |
| Citizen CTF view and inbox | `apps/citizen/` | Foreground, core 0 |
| Settings saves, scores, mailbox and unlock | `experiment/ctf/zeniba_ctfstore.py`, `experiment/ctf/zeniba_mailbox.py` | Frozen shell extensions |

`apps/ctf/app.json` is `{"v": 1, "name": "CTF Controls", "worker": "worker.py", "service": "ctf", "display": {"width": 160, "height": 120, "format": "rgb565"}}`.

One image carries the frozen parts, and it does not change V1. `tufty2350-ctf` is the native networking image with the two frozen modules, the HTTP server and the radio binding ([install and play](ctf-install.md)). Nothing may turn its radio on for the public before the gates in the [design](ctf.md#can-we-run-it-at-congress) pass.

App code runs on MicroPython 1.29 and on CPython 3 in tests. It uses no module outside the [built-ins an app may import](author-guide.md#imports-and-files). Every file stays under 64 KiB. All text for the badge is printable ASCII, at most 26 characters a line.

## Names and values

| Name | Value |
| --- | --- |
| Challenge IDs | Phone: `lease`, `cache`, `route`. Expert: `relay`, `ranges`, `zones`. |
| Seed | An integer from 0 to 2^32 - 1, written as 8 lowercase hex digits. Public. The worker draws one per session and challenge. |
| Answer | A list of small non-negative integers. `lease`: 4 distinct card numbers from 0 to 7, in order. `cache`: 3 numbers from 0 to 2, one address for each delivery. `route`: 3 numbers from 0 to 3, one desk for each parcel. |
| Code | 6 characters of `U`, `D`, `A` and `B`, for the UP, DOWN, A and B buttons. C stays Hide. |
| Nickname | 1 to 16 printable ASCII characters after trimming spaces. Its key is the nickname with ASCII letters in lower case. Two nicknames with one key are one player, shown as first written. |
| Session ID | A positive integer that is never reused while the worker runs |
| Season | 1 to 24 characters of `a`-`z`, `0`-`9` and `-`, starting with a letter or digit |
| Flag | `CTF{...}`, up to 26 characters. Decoration only: nothing accepts one as proof. |

### The generator

Python and JavaScript must produce identical rounds. Values are unsigned 32-bit integers, `>>` shifts in zeros, and strings are their ASCII bytes. The product in `below` is the one exception to 32 bits: it is exact, at most 48 bits wide, and its high half is the result.

```text
fnv(s)        h = 0x811C9DC5; for each byte c of s: h = ((h ^ c) * 0x01000193) mod 2^32
              return h
mix(z)        z = ((z ^ (z >> 16)) * 0x21F0AAAD) mod 2^32
              z = ((z ^ (z >> 15)) * 0x735A2D97) mod 2^32
              return z ^ (z >> 15)
stream(id, seed)   state = fnv(id + "." + seed as 8 hex digits)
next()        state = (state + 0x9E3779B9) mod 2^32; return mix(state)
below(n)      floor(next() * n / 2^32), for 1 <= n <= 65536
shuffle(a)    for i from len(a) - 1 down to 1: swap a[i], a[below(i + 1)]
code(id, seed, answer)
              h = mix(fnv("code." + id + "." + seed as 8 hex digits + "." + answer))
              answer is its numbers in decimal joined with "-", for example 5-0-3-6
              character k (0 to 5) is "UDAB"[(h >> (2 * k)) & 3]
```

JavaScript multiplies with `Math.imul` in `fnv` and `mix` and keeps values unsigned with `>>> 0`. In `below` it uses an ordinary product, which a double holds exactly, and `Math.floor`.

The code is a short check and not a proof. There are 4,096 codes for 1,680 possible lease answers, so two answers can have the same code. The page therefore checks the answer itself and shows a code only for the right answer. The worker compares a typed code with the right answer's code and a compact answer with the answer.

### `rounds.py`

| Call | Result |
| --- | --- |
| `PHONE` | `("lease", "cache", "route")` |
| `make(id, seed)` | The round's facts: dicts with `str` keys, lists, strings and integers only. The answer is not in it. |
| `solve(id, facts)` | The answer, worked out from the facts alone and not from generator state |
| `code(id, seed, answer)` | As above |
| `check(id, seed, code)`, `check_answer(id, seed, answer)` | `bool`. Malformed input is `False`, never an exception. |
| `hint(id)`, `lesson(id)` | One paragraph of ASCII, at most 240 characters |
| `cards(id, seed)` | The same facts for the badge: a list of pages, each a list of at most 8 lines of at most 26 characters |
| `picks(id, seed)` | One entry for each number of the answer: `(prompt, [label, ...])`, for the compact view |

CTF01 documents the facts of each round in `docs/ctf-rounds.md`. `tests/ctf/vectors.json` is a list of `{"id", "seed", "facts", "answer", "code"}`, where `seed` is an integer, with at least 50 seeds a round, among them 0 and 2^32 - 1. The Python and JavaScript tests both read it.

### `settings.py`

| Call | Result |
| --- | --- |
| `parse(raw)` | `(Settings, None)` or `(None, (field, reason))`. `field` is a path such as `challenges[2].points`, or `""` for the whole file. Neither string repeats a value from the file. Both fit 26 characters a line on at most 2 lines. `MemoryError` if memory runs out, which says nothing about the file. |
| `dump(settings)` | The canonical document as UTF-8 bytes, at most 2,048. `parse(dump(s))` equals `s`. |
| `Settings.replace(**changes)` | A new validated `Settings`, or `ValueError((field, reason))` |
| `Settings.points(id)` | The points, or `None` if the challenge is not selected |
| `Settings.rules()` | The scoring rules as `[[id, points], ...]` in the fixed challenge order, to compare with a season's frozen rules |

| Field | Accepted |
| --- | --- |
| `version` | `1` |
| `season` | As above |
| `mode` | `offline`, `phone` or `hotspot` |
| `site` | `https://`, a domain name with at least two labels, an optional port from 1 to 65535 without leading zeros and a path that starts and ends with `/`. At most 80 bytes. A label is 1 to 63 of `a`-`z`, `0`-`9` and `-`, not `-` at either end, and the last label starts with a letter. The path holds `A`-`Z`, `a`-`z`, `0`-`9`, `-`, `.`, `_`, `~` and `/`, with no empty, `.` or `..` segment. So there is no user name, query, fragment, escape or IP address. |
| `ssid` | 1 to 32 printable ASCII characters without a space at either end. Refused without regard to case: names that start with two digits and `c3`, and `eduroam`, `freifunk` and `spacenet` anywhere in the name. |
| `channel` | `1`, `5`, `9` or `13` |
| `maxPlayers` | `1` or `2` |
| `inbox` | `acceptMessages`, a boolean, and `capacity`, 1 to 50 |
| `challenges` | 1 to 6 objects with a known `id`, each at most once, and `points` from 1 to 100. A challenge that is not listed is off. |

Every field is required. An unknown field, a field given twice, a number that is not a plain integer and a file over 2,048 bytes are errors. A UTF-8 byte-order mark at the start is allowed. A site whose host ends in `.example`, `.invalid`, `.test` or `.localhost` parses, and `Settings.placeholder` is then `True`: phone mode is unavailable until it is replaced.

`settings.py` is the only owner of this schema. The worker parses a document before it uses or saves it. The store checks size, encoding and that the top level is an object, and knows no field.

### `game.py`

Pure rules, with no import from the firmware. The caller supplies the saved season, runs the store and draws the random numbers. An error is one of the service's codes. [Notes for the caller](ctf-game.md) are on their own page.

| Call | Result |
| --- | --- |
| `Game(settings, season, rand)` | `season` is what the store's `season()` returned. `rand()` returns a 32-bit integer. `ValueError("season")` if frozen rules differ from the settings. |
| `join(nick)` | `(sid, nick, points)`, with the nickname as first written, or an error code as a string |
| `end(sid)` | Frees the slot. Awards stay. `None`, or an error code as a string. |
| `seed(sid, id)` | The session's seed for that challenge, drawn on first use and kept until the session ends, or an error code as a string. No two running sessions have the same seed for a challenge. |
| `submit(sid, id, kind, value, now_ms)` | `kind` is `code`, `pick` or, for a live round, `solved`, whose `value` is the seed of the round that was solved. One of `("award", nick, id)` for the store, `("done",)` if it is solved already, `("wrong",)`, `("wait", ms)` or `("err", code)`. |
| `committed(nick, id)` | The store has the award, whether its call returned `True` or `False`. Adds the points if they are missing, and only now may the worker report success. |
| `failed(nick, id)` | The store certainly does not have it. The player may submit again. Does nothing if the award is not waiting. |
| `reload(season)` | `ValueError("season")` as above. Takes over the awards of a newly read `season()`. An award enters the points once, however often it is seen. A waiting award that is in it is settled as by `committed`. One that is not in it keeps waiting. |
| `board(offset, limit)` | `(total, [[rank, nick, points], ...])`, or `"args"` |
| `progress(sid)` | `[[id, points, done], ...]` for the selected challenges, or `"sid"` |

After three wrong submissions for one player and challenge, further ones are refused with `wait` for 30 seconds. Then the count starts again from zero. It belongs to the nickname, so ending the session and joining again does not clear it. The game may forget a nickname without an award once 16 of them have no session, which clears its count and its spelling. Nothing else in the game depends on time.

A repeated submission of a solved challenge succeeds with `new` false and adds nothing. While an award waits for the store, the same submission is refused with `busy`, so a client can only repeat it.

When `award` raises anything but `EIO`, nothing was written: the worker calls `failed` and answers `store`, or `full` for `ENOSPC`. After an `EIO` it answers `store` and reads the season again:

- The season has the award: `reload` settles it, and the next submission is `done`. A `failed` after it has no effect.
- The season was read and lacks the award: `reload`, then `failed`.
- The season cannot be read: neither is called. The award keeps waiting and its submissions stay refused with `busy`. The worker repeats the read every 5 seconds until it succeeds or the game stops. The next start reads the season from flash.
- `reload` raises `ValueError("season")`: something else wrote the season, which no part of this design does. The worker ends the sessions, listeners and hotspot as `stop` does, but goes to `nostore` with the reason in `why` and stays there until the wearer stops it. The store object is there, so `ready` and `stop` still work. It does not return to `off`, so one run of the worker never has two games.

Over the badge's own network a session is bound to a random 128-bit token in a cookie, which a reconnecting browser sends again. The page draws the token and sets the cookie with `SameSite=Strict` before it asks to join, so a lost reply does not lose the session. The cookie is not `HttpOnly`, because the firmware's HTTP server sends no `Set-Cookie`. The nickname alone never takes over a live session: `join` answers `taken`, and the wearer can end the old one. The IPC service uses session IDs, because the wearer's own screen is the only client.

## The service `ctf`

[IPC](ipc.md) carries at most 512 bytes a message. A request is a list: the operation, then its arguments. A reply is a dict. A refused request replies `{"err": code}`, with `code` one of `args`, `state`, `full`, `taken`, `nick`, `sid`, `off`, `wait`, `busy`, `dirty`, `store`, `season`, `radio`, `denied` or `unknown`. `wait` also has `ms`. `busy` can answer any request, also when memory runs out: nothing has changed, and the client sends it again later. One exception: a `join` that runs out of memory may have made the game forget [idle nicknames](#gamepy). [Notes for clients](ctf-worker.md) are on their own page.

| Request | Reply |
| --- | --- |
| `["hello"]` | `v` (1), `state`, `why` (empty if there is nothing to say), `mode` and `season` (`None` without valid settings), `open` (admissions), `rev`, `players` as `[[sid, nick, points], ...]`, and `live: True` only while the hotspot is up and a selected challenge is a live round that can be played |
| `["board", offset]` | `n`, `rows` with at most 5 entries |
| `["join", nick]` | `sid`, `nick`, `points` |
| `["list", sid]` | `ch` as `[[id, points, done, available], ...]` |
| `["round", sid, id]` | `seed` as 8 hex digits, `done`, `url` or `None` |
| `["cards", sid, id, page]` | `n`, `lines` |
| `["picks", sid, id, index]` | `n`, `prompt`, `labels` |
| `["code", sid, id, code]`, `["pick", sid, id, answer]` | `ok`, `new`, `points` (the player's total), `flag` when `ok`. Sent after the award is committed. |
| `["text", id, "hint" or "lesson"]` | `text` |
| `["invite"]` | `on`, `qr`, `line`. `on` in a phone or hotspot game with open admissions, and then `qr` has the address. |

`hello`, `text` and `invite` work in every state. The others need `on`, and `join` open admissions as well, or the reply is `state`. A wrong answer has `ok` and `new` false.

Bounds that keep every message under 512 bytes: `why`, `prompt` and `line` have at most 52 characters, `qr` 120, `text` 240, `lines` 8 of 26, `labels` 8 of 26. The worker's tests encode the largest message of each kind.

The handler of an IPC service cannot see who sent a request. Requests that change the game therefore carry a ticket, which only the running Controls instance gets from the firmware ([below](#zeniba_ctfcontrols-for-the-foreground-of-the-package-ctf)). They are `["admin", ticket, verb, ...]`, and a wrong or old ticket is `denied`:

| Verb | Allowed in | Reply |
| --- | --- | --- |
| `"ready"` | Any state, once the store object is there | `rows` as `[[name, ok, text], ...]`, at most 6, with 12 characters of name and 26 of text |
| `"get"` | `off`, `on` or `stopping` | `mode`, `season`, `players`, `ssid`, `channel`, `accept`, `cap`, `dirty`, `ch` as `[[id, points], ...]` with 0 points for a challenge that is off |
| `"site"` | `off`, `on` or `stopping` | `site` |
| `"set", field, value` | `off` | `dirty`. Changes the draft only. `field` is `mode`, `season`, `players`, `accept` or a challenge ID, whose value is its points or 0. |
| `"save"` | `off` | `ok`. `store` if the file changed since it was read. The worker then loads it again and the draft is gone, as after an uncertain write. After any other error the draft is kept. |
| `"revert"` | `off` | `dirty` |
| `"start"` | `off` | `state`. `season` if the season's frozen rules differ, `radio` if the mode is not available, `dirty` if the draft is not saved. Admissions are open. |
| `"key"` | `on`, hotspot only | `ssid`, `key` (12 characters of `a`-`z` without `l` and `o`, and `2`-`9`) and `url` for the join screen. `radio` after the network went down. The key is drawn at each start and kept in memory only. |
| `"open", bool` | `on` | `open`. Admissions only, running sessions go on. `True` is `radio` after the network went down. |
| `"accept", bool` | `on` | `accept`. Visitor messages, until the worker stops. |
| `"end", sid` | `on` | `ok` |
| `"reset", season` | `off` | `ok`. The name must be the current season's, or the reply is `args`. `dirty` if the draft is not saved, as it would be gone. |
| `"stop"` | Any state, once the store object is there | `sessions`, `listeners` and `radio`: what was verified as ended, `why` if something was not. Then the worker exits. It does not wait for the store. A second `stop` gets the reply, and the first is `busy`. |

`set`, `save`, `revert`, `start` and `reset` are `busy` while a save, a start or a reset is under way. `save` and `reset` reply after the file and the season were read again. `state` is `nostore` meanwhile, and these five verbs are still `busy` and not `state`.

The network address, channel and site change over USB only. Settings never change during a game: `set` and `save` work in `off`, and a file edited over USB is read at the next boot.

A foreground has one request outstanding and one timer. The worker uses one operation entry for the service, one for its timer, one for the network and one for a second timer while it writes replies, of the eight an instance has.

`state` is `invalid` (settings, with the reason in `why`), `nostore`, `off`, `on` or `stopping`. The worker is in `nostore` until the store object has arrived and it has read the settings and the season, so a view sees that state for a moment at every start. It stays there in an image without the object, if four tries, one or two seconds apart, cannot read the settings (`EIO` or `ENODEV`), and after a [season with other rules](#gamepy) during a game. `why` says which. If only the season cannot be read, the state is `off` with the reason in `why`, also when a `start` finds that out: `start` reads it again and answers `store` while that fails, `reset` deletes a damaged record, and another season name can be saved. No settings file, one over 2,048 bytes (`EINVAL`) and one that `parse` refuses are `invalid`. Without the object no ticket can be checked, so every admin verb is `denied` and the wearer stops the worker in Processes. `rev` changes with every award, session and settings change, so a view knows when to ask for more. A session ID is valid for one run of the worker. A foreground therefore gets a token from `lookup("ctf")`, sends every request to that token and not to the name, and forgets its session, seeds and invitation when it hears `MISSING` or `PEER_GONE`. A new token starts from `hello`.

`url` depends on the mode: `None` in offline mode, `http://192.168.4.1/` with the same fragment in hotspot mode and `site` in phone mode. In phone mode the puzzle address is `site` followed by `#`, the challenge, `.` and the seed, for example `https://game.example/#lease.1a2b3c4d`. The nickname is never part of it.

The worker starts in `off` after every boot and the hotspot is down. Station Wi-Fi is not the CTF's: it follows the network saved in Settings, and starting the hotspot ends it. [Controls](ctf-controls.md) offers the hotspot, phone and offline modes. Only Controls turns the game on, so nothing comes back by itself after a compliance stop, a crash or a power cut. **Stop CTF** closes admissions and listeners, releases the radio, checks that the access point is down, ends the sessions, replies with what it verified and then exits. To play again, the wearer presses B on CTF Controls in the launcher, which starts the worker, then A, which opens Controls, and selects Start.

The worker's own cleanup is not enough, because a crash or a Processes stop gives it no chance to run. In the hotspot image the firmware takes down the listeners and the access point whenever the worker's instance ends, and on sleep, USB entry and soft reset. [CTF access point](ctf-radio.md) has the calls, the rules for the caller and what each end does. Three things follow from it:

- The worker reads `znet.info()` for the answer that the access point is down: mode off and phase down. Down means that the radio chip has no power, and the firmware read that back. If it cannot, the badge restarts with the radio off, so a Stop may end with a restart and no reply.
- Station Wi-Fi stays off after the hotspot, also after a Stop, until the wearer selects Reconnect in Settings or the badge wakes or restarts. While the hotspot is up, Settings refuses to change Wi-Fi.
- Only `tufty2350-ctf` has the hotspot, and it starts only when the worker asks. The other images have no `znet` with `claim_radio()`. Controls then says that hotspot mode is not available.

If the hotspot goes down during a game, the worker closes admissions and takes the server and the radio down. `state` stays `on` with the reason in `why`, and sessions can go on at the badge. Nothing starts the network again before the wearer has stopped the worker and started a new game.

The badge's [HTTP routes](ctf-web.md#routes) are a fixed list: the page files, join, the player's rounds, an answer, the leaderboard and [sending a message](ctf-web.md#messages). None of them reaches an admin verb or reads a message.

## Frozen services

An app should not write files itself, though nothing stops `open()`. Shell extensions write for it and check sizes, names and limits themselves. Like [`zeniba_wearer`](author-guide.md#the-wearers-profile-zeniba_wearer), each puts an object into one instance's module cache after `start()` has returned and then posts `EV_STORE` (`0x4230`) with 0 as its argument. A post that a full queue refuses is repeated on a later step. Apps are cooperative here as everywhere in V1: the rules below stop mistakes and nosy visitors, not a hostile app.

These services were designed before the file systems had a [lock](file-access.md) of their own. So all their file work runs on core 0, where the shell's own file work runs. The design stays, also because a file call on one core can make the other one wait. The worker is on core 1 and gets its results later. The foreground is on core 0 and its calls are direct. The loader's reads for the worker are the one thing left on core 1. They hold the loader's files mutex, which the shell's reads and writes of the public volume do not take. The lock below it covers both. The CTF keeps one rule: **the worker looks at the public volume only while it loads**, and at the private volume never. It imports every module it uses, built-in ones too, before its `start()` returns, and afterwards it neither imports nor calls `_zeniba.read`. A later `import json` would search the package first, even if the module was imported before. The one exception is `import zeniba_ctfstore`, once `EV_STORE` with 0 has arrived: the module cache answers it without a look at the volume. Whatever else it needs from the public volume it asks this store for, the pages of a hotspot game too, which it loads before it opens admissions. The store accepts no request before `start()` has returned, so its own work on the public volume never meets a read of the worker.

Loading itself can still overlap work on core 0 that does not take the mutex: a launcher rescan, a settings write, or the read of `/system/ca.der` when a boot or a wake starts the network. (`tufty2350-ctf` reads that file later, [at the start of a verified transfer](ctf-flash.md#when-the-trust-anchor-is-read), which cannot fall into the load of the CTF worker.) The shell waits up to 1 second (`WORKER_START_MS`) for a worker it starts and does none of these meanwhile, so only a slower load is exposed. That is so for every worker the shell starts in V1 and not special to the CTF. A worker that a foreground starts gets no such wait, so Controls never starts the CTF worker itself. The load time of the CTF worker on a badge is evidence to collect. The [file system lock](file-access.md) makes this overlap safe in `tufty2350-ctf` since 31 December 2026. In V1 and in the CTF build for 40C3 it is open.

`EINVAL`, `EACCES`, `ESTALE`, `ENOSPC`, `EBUSY` and `ENODEV` from a write mean that it was refused before anything was written. The store checks sizes, limits and free space first. Any error after the first operation that may have changed flash is raised as `EIO`, whatever the file system called it. `EIO` from a write is uncertain: the old or the new record may be on flash. The caller reads again before it decides, and never reports success.

### `zeniba_ctfstore`, for the worker of the package `ctf`

Each call returns a request number. When the work is done, `EV_STORE` arrives with that number, and `result(n)` returns the value or raises the error, once. At most 4 requests are outstanding, and a fifth is `OSError(EBUSY)`. Requests run in order. A request runs from start to end in one step of the shell. A `MemoryError`, an `OSError` without an errno, or a `ValueError` without arguments, from any of these calls means that memory ran out and says nothing about the request: a call that makes a request has then queued nothing, and `result(n)` still has the result. The worker calls again later. It treats none of them as a refused write. If the worker stops, those not yet started are dropped.

| Call | Result |
| --- | --- |
| `settings()` | `(raw, token)`: the bytes of `/system/apps/ctf/settings.json`. Without that file, those of `settings.new` beside it, if a cut save left it there and it is a whole JSON object. Otherwise `raw` is `None`. A file over 2,048 bytes is `OSError(EINVAL)`, one that cannot be read `OSError(EIO)`. `OSError(ENODEV)` while the public volume is not mounted. |
| `page(name)` | The bytes of the file `name` in `/system/apps/ctf/www/`, at most 64 KiB, or `None`. `name` is one plain file name. A larger file is `OSError(EINVAL)`, one that cannot be read `OSError(EIO)`. `OSError(ENODEV)` while the public volume is not mounted. |
| `save_settings(raw, token)` | Replaces the file and returns a new token. `OSError(ESTALE)` if the file is not the one the token names. At most 2,048 bytes of UTF-8 JSON with an object at the top. |
| `season(name)` | `{"rules": [[id, points], ...] or None, "players": [[nick, [id, ...]], ...]}`. A record that is damaged, oversized or cannot be read is `OSError(EIO)`. `OSError(ENODEV)` while the private volume is not mounted. |
| `award(name, rules, nick, id)` | `True` for a new award. `False`, with nothing written, if this season, nickname key and challenge have one. The first award of a season stores its rules in the same commit. `ValueError` if they differ later. |
| `reset_season(name)` | Deletes that season's awards and rules |
| `mail_append(note, contact, sub)` | `True` when stored, `False` if this submission is stored already. `OSError(EACCES)` while paused, `OSError(ENOSPC)` when the mailbox is full. Malformed text or a malformed `sub` is `OSError(EINVAL)` at the call. The only control character allowed is a line feed in the note, so the form handler turns CR LF into LF first. |
| `mail_limit(accept, capacity)` | Sets what `mail_append` accepts, for this instance of the worker only. A new worker accepts nothing until its first call. `capacity` is 1 to 50. A lower capacity discards nothing. |
| `controls(ticket)` | At once, not as a request: whether the ticket belongs to the Controls instance in the foreground slot. Core 0 keeps the current ticket in one field of the object and clears it when that instance ends. The call only compares, and asks the supervisor nothing. |

Limits: 8 seasons, 64 players a season and 6 awards each. The scores are in `/zeniba/ctf/` on the private volume, where a record is replaced in one commit.

The settings file is on the public FAT volume, which has no such commit. A save follows the steps of the [saved network configuration](network-config.md#what-a-successful-save-means), with `settings.new` as the staged file: promote a staged file that `settings()` would return, write and close `settings.new`, rename it, read it back.

Replacing a flash sector is an erase and then a program. What a power cut leaves depends on where it falls:

| Cut | Next `settings()` |
| --- | --- |
| Between two sector replacements | The complete old or the complete new document, under one of the two names |
| Inside the replacement of a sector with file data | The old document. Only `settings.new` is ever written, and `settings.json` is still there. |
| Inside the replacement of a directory or allocation sector, also after its erase and before its program | No promise. The public volume may be damaged, as by any FAT write in V1. |

In the last case the boot offers V1's recovery if it finds the volume corrupt, and the wearer copies the package and the settings over USB again. If the volume still mounts and the package itself is intact, a missing or broken settings file is reported as `invalid` and no game starts. A cut in the directory sector of the folder `ctf` can take `worker.py` with it on a volume that still mounts. The launcher then marks the package as invalid, V1 offers no recovery for it, and the wearer copies the package over USB again. The scores and messages are on the other volume and are not affected.

`sub` is a submission ID of 16 hex digits that the page draws for each message, unrelated to any game session. The mailbox stores it with the message and remembers the last 16 after their messages are deleted. A known ID is answered before the limits are checked, so a visitor who repeats a delivered message hears that it was delivered, even when the mailbox is full or paused by then.

### `zeniba_ctfcontrols`, for the foreground of the package `ctf`

`ticket()` returns 8 hex digits, drawn anew for every instance and worthless once it has ended.

### `zeniba_mailbox`, for the foreground of the package `citizen`

| Call | Result |
| --- | --- |
| `unread()` | The number of unread messages. Needs no unlock. |
| `watch(count)` | Arms one notice, replacing an earlier one. `EV_MAIL` (`0x4231`) arrives once when the number of unread messages differs from `count`, also if it differs already. |
| `unwatch()` | Drops the notice. One already in the queue may still arrive and means nothing. |
| `has_pin()` | Whether the wearer has set a PIN |
| `unlock(pin)` | 0 when open, -1 for a wrong PIN, or the milliseconds until the next attempt is allowed. `OSError(EPERM)` without a PIN set. |
| `lock()` | Always safe |
| `list(offset, limit)` | Newest first, `[[mid, unread, has_note, has_contact], ...]`. Needs the unlock, as do the calls below, or raises `OSError(EACCES)`. |
| `read(mid)` | `(note, contact)`. Changes nothing. |
| `mark(mid)`, `delete(mid)` | Commit, then return |

The object arrives with `EV_STORE` and 0, like the store. An unknown `mid` is `OSError(ENOENT)`, a malformed argument `OSError(EINVAL)`, and a malformed PIN is not counted as an attempt. A damaged record or a failed write is `OSError(EIO)`. `EV_MAIL` carries 0. It also arrives, once, when the count cannot be read. [CTF mailbox](ctf-mailbox.md) has the details.

The PIN is 4 to 8 presses of UP, DOWN, A and B, passed as a string of `U`, `D`, `A` and `B`. The wearer sets it on the Settings page **Citizen inbox**, which asks for the old one first. The badge stores a salted hash. A forgotten PIN can only be reset together with deleting all messages, after a confirmation.

Five wrong attempts in a row lock the inbox for 5 minutes. An attempt is counted on flash before its result is known, and a right PIN clears the count. If the count cannot be written, `unlock` raises and the inbox stays locked. The 5 minutes run on the monotonic clock, because the badge's date may be unset or changed. A restart starts the 5 minutes again, during a lockout and also after one, as long as no attempt followed it.

The unlock belongs to one instance and ends after 60 seconds without a call that needs the unlock, with `lock()`, and in the firmware on HOME, sleep, USB mode and the end of the instance. HOME holds the app with its memory intact and without running it. The launcher covers the screen at once. After a resume Citizen drops the text it still has before it handles a press or draws. A full queue can swallow `EV_RESUMED`, so its [full-queue rule](citizen-app.md#modules) does the same.

A message is at most 280 bytes of note and 120 of contact. Control characters other than a line break in the note are refused before anything is written.

## Tasks

Branches are `ctf/CTFnn-name`. Follow the [delegated implementation](../AGENTS.md#delegated-implementation) workflow. "Badge" in the last column means that host tests finish the task and the named evidence stays open.

| ID | Needs | Owns | Done when |
| --- | --- | --- | --- |
| CTF00 | - | These two pages | Reviewed and merged |
| CTF01 | - | `rounds.py`, `vectors.json`, `docs/ctf-rounds.md` | Every seed in a large sample has exactly one answer, `solve` finds it, and both Pythons match the vectors |
| CTF02 | - | `settings.py`, `docs/ctf-settings.example.json` | Every rule of the table has an accepting and a refusing fixture on both Pythons |
| CTF03 | CTF01 | `apps/ctf/www/` | The JavaScript matches the vectors, and the three rounds can be solved by touch with no request after loading |
| CTF04 | CTF01, CTF02 | `game.py` | Two sessions, repeats, stale sessions, mix-ups, a full store and ranking with ties are covered |
| CTF05 | - | `zeniba_ctfstore.py` without mail, `zeniba_ctfcontrols`, `tufty2350-ctf-badge` (retired by CTF19) | Host tests cut the power at every erase and program of a save and find what the [settings table](#zeniba_ctfstore-for-the-worker-of-the-package-ctf) says, scores are old or new at every cut, a failure after the first write is `EIO`, and the image audit passes with V1 unchanged. Badge: flash pauses. |
| CTF06 | CTF05 | `zeniba_mailbox.py`, the mail calls, the Settings page | The storage cases of the [design](ctf.md#storage-and-acceptance) pass on the host |
| CTF07 | CTF01, CTF02, CTF04, CTF05 | `worker.py`, `app.json` | The offline and phone modes run under the real shell with two clients. A test fails if the worker looks at the public volume after `start()`, by an import or otherwise. Counting the files it reads is not enough. Badge: load time. |
| CTF08 | CTF07 | Controls | Settings, readiness, start, admissions, messages, ending a session, season reset, scores, the join screen and Stop work from the buttons for the hotspot and offline modes, with confirmations. The hotspot is tested against a fake worker. |
| CTF09 | CTF07 | Citizen's CTF view, invitation and leaderboard | The existing Citizen checks still pass, and an unavailable worker shows a message |
| CTF10 | CTF06, CTF09 | Citizen's envelope and inbox | Hide, HOME, timeout and app switch leave no message text behind, also when HOME is pressed with a full event queue and an open note |
| CTF11 | - | HTTP subset image, measured | Flash and SRAM figures against the reserve. No radio yet. |
| CTF12 | CTF11 | Radio binding in `tufty2350-ctf`, firmware teardown | The open items of `znet_radio_lifecycle.h` are closed or named as gates. The access point and listeners go down on worker exit, crash, Processes stop, sleep, USB entry and soft reset. Badge: H02. |
| CTF13 | CTF12 | Event radio profile | Rates, interval, width and power are set through the driver and read back, [as far as the radio can tell](ctf-radio.md#radio-profile). Built with CTF12. Badge: independent capture. |
| CTF14 | CTF03, CTF06, CTF07, CTF11 | Badge-hosted pages, join, phone rounds, leaderboard, visitor form | Bounded requests on the host transport, with slow and repeated ones. Badge: phones, after CTF12 and CTF13 and their gates. |
| CTF15 | CTF14 | [Response headers](ctf-live-rounds.md#response-headers-ctf15) in the HTTP server binding | Host tests cover the limits, the refused names and values, 206, 412 and 416, and unchanged bytes without headers |
| CTF16 | CTF11, CTF12 | [Datagrams](ctf-live-rounds.md#datagrams-ctf16) for the worker of `tufty2350-ctf` | Measured memory. Host tests with real lwIP cover every end of an endpoint, a flood and calls from core 1. V1 and `tufty2350-netnative` are byte-identical. |
| CTF17 | CTF01 | `ranges.py`, `relay.py`, `zones.py`: the [rules](ctf-live-rounds.md#rules-ctf17) of the three live rounds | A reference solver that uses only what is on the wire solves each round for many seeds and secrets on both Pythons, and the obvious shortcuts give a wrong answer |
| CTF18 | CTF10, CTF19, CTF25 | [Rehearsal procedure](ctf-rehearsal.md), [the hour before](ctf-event-hour.md), the full example settings and the measured sizes of the finished image | Numbered steps for the maintainer, with the evidence each gate needs. A test fails if an example lacks a round. Badge: the rehearsal. |
| CTF19 | CTF06, CTF08, CTF12, CTF13, CTF14, CTF20, CTF21 | Frozen services in `tufty2350-ctf`, hotspot in the worker | The hotspot screens of [Controls](ctf-controls.md) work with the real worker: access point start, the join credential, pausing messages, and a Stop that reports each verified step or its failure. The finished image leaves at least 384 KiB of the firmware partition free. Badge: only after the evidence of CTF12 and CTF13. |
| CTF20 | CTF11 | Flash reductions in `tufty2350-ctf` only | The image with HTTP is above the reserve, which stays as it is, and the distance with the radio parts is measured. Whatever is left out is shown to be unused. Changes to shared code apply through a patch or a build switch for this image, so the other images stay byte-identical. Badge: timing, if the Rust library is built for size. |
| CTF21 | CTF20 | The stack of core 0 in `tufty2350-ctf` | The longest static chain of every native call stays below the 12 KiB with a stated margin for Python frames and interrupts. An overflow of core 0's stack faults instead of writing below it. An audit limits the frame size. Other images stay as they are. The stack of core 0 is enlarged or guarded, so that [Set PIN and an award](ctf-flash.md#the-store-and-the-mailbox) cannot overrun it. Badge: stack peak, with `stack_peak` of `_zeniba.stats()` read after Set PIN and after an award. |
| CTF22 | CTF12, CTF14, CTF19 | Automated hotspot bench test, `tools/hwbench/ctfbench.py`, [ctf-bench.md](ctf-bench.md) | Host tests with fakes cover the backup, the refusals, the game over HTTP and the restore of the laptop's Wi-Fi. A run refuses a badge, image or backup that does not match. Badge: the bench run. |
| CTF23 | CTF06, CTF14, CTF19 | The message form on the badge's page and `POST /api/message` | Host tests cover a visitor while both places are taken, paused and full, a failing store, a repeat after a lost reply, the largest body, five at once with an award between them, and script-like text, which stays text. Badge: phones, after CTF12 and CTF13 and their gates. |
| CTF24 | CTF19 | Phone mode in Controls. The simplified stand-in app and the reduced demo settings are gone. | Controls offers `phone` when the site is no placeholder, and says why when it is one |
| CTF25 | CTF15, CTF16, CTF17 | The live rounds in the [worker, the page and Citizen](ctf-live-rounds.md#worker-and-page-ctf25) | Two players solve all six rounds against the fake network, and a standard HTTP and DNS client solve theirs against the real modules |
| CTF26 | CTF12, CTF13 | A hotspot start that reads the rates in use, tries again within the venue rules and logs every setting | Host tests with a model of the radio for each way it can answer. No rate under 12 Mbit/s ever goes on the air. Badge: the start, then an independent capture. |
| CTF27 | CTF14 | A web server in the worker that loses no request, and shorter waits | Host tests: with memory running out at any point of the intake, every request is answered or its connection is closed. A request over the limit is closed. A saved answer that comes late is still sent. The page load is measured before and after. The facts of a round are made once for each session and round. |
| CTF28 | CTF15, CTF27 | A deadline in the HTTP server for a request that the app never answers | Host tests: the connection closes at the deadline and its place is free again. A slow answer from the store stays inside it. |
| CTF29 | CTF09, CTF24 | Phone games for points in Citizen: the address of a round as a QR code, and the six buttons that the phone shows as its answer | Host tests with the real worker play the three phone rounds through the address and the code, for two players in turn. A code of another round or seed gives nothing. HOME, C and the end of the worker leave no address on the screen. Badge: scan with two phones. |
| CTF30 | none | Two cores that compile at the same time: the native images give up the parser's shared memory | The boot of a foreground app and a worker that froze in the emulator runs. An audit of each native image fails if a parse can still use the shared memory once core 1 runs. V1 stays byte-identical at this task; [HF16](v1-hardware-fixes.md#hf16--an-app-and-a-worker-can-load-at-the-same-time) later gave V1 the same change. Badge: a boot with the full CTF and Citizen. |
| CTF31 | CTF25, CTF28 | Hardening after the review of CTF25: what holds when memory runs out in the live rounds, a bound on the page's answer, the menu without the hotspot and a test of the server's full event queue | Each planted defect is caught. A request over the badge's limit is not sent. No firmware change. |
| CTF32 | CTF25, CTF30, E05 | The CTF image with Citizen and the CTF worker in the boot slots in the emulator's [smoke check](../tools/sim/README.md) | The check boots the restored app with a PSRAM delay that crashed the image before CTF30, sees both apps running, and fails on the old parser |

CTF10 is done on the host: [the inbox](ctf-citizen.md#the-inbox). It has not run on a badge. On the same hand count as below, its `unlock()` and `delete()` leave 17,256 bytes of core 0's stack free with the hotspot up and 15,176 with a saved network, of the 26,624 that K03 gave it.

CTF19 landed before CTF21, which its row lists as needed. Task K03 of the kernel stability work has since done what CTF21 asks, in every native networking image and not only in this one. Core 0 has 26 KiB of stack with a guard below it, so the chains are no longer held below 12 KiB. The audit limits the frames and the native calls, and the guard faults on an overflow ([ctf-flash.md](ctf-flash.md#stack)). The badge's part is open: `stack_peak` and `stack_fault` after Set PIN, an award and the Wi-Fi calls in Settings.
