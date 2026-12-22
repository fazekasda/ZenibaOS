# CTF interfaces and tasks

This page fixes what the parts of the [Model Citizens CTF](ctf.md) agree on, so they can be built and reviewed separately. A task that needs a different interface changes this page in the same pull request. Nothing here has run on a badge.

## Parts

| Part | Where | Runs on |
| --- | --- | --- |
| Phone round rules | `apps/ctf/rounds.py` | Worker, core 1 |
| Phone round page | `apps/ctf/www/` | A phone browser. The same files are the static HTTPS site and the badge's own pages. |
| Settings schema | `apps/ctf/settings.py` | Worker |
| Sessions, awards and ranking | `apps/ctf/game.py` | Worker |
| Service `ctf` | `apps/ctf/worker.py` | Worker, independent, started at boot or with B in the launcher |
| CTF Controls | `apps/ctf/main.py` | Foreground, core 0 |
| Citizen CTF view and inbox | `apps/citizen/` | Foreground, core 0 |
| Settings saves, scores, mailbox and unlock | `experiment/ctf/zeniba_ctfstore.py`, `experiment/ctf/zeniba_mailbox.py` | Frozen shell extensions |

`apps/ctf/app.json` is `{"v": 1, "name": "CTF Controls", "worker": "worker.py", "service": "ctf", "display": {"width": 160, "height": 120, "format": "rgb565"}}`.

Two images carry the frozen parts, and neither changes V1:

- `tufty2350-ctf-badge` is the V1 candidate with the two frozen modules. It can play the offline and phone modes.
- `tufty2350-ctf` is the native networking image with the two frozen modules, the HTTP server and the radio binding. Nothing may turn its radio on for the public before the gates in the [design](ctf.md#can-we-run-it-at-congress) pass.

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

Python and JavaScript must produce identical rounds. All arithmetic is on unsigned 32-bit integers.

```text
fnv(s)        h = 0x811C9DC5; for each byte c of s: h = ((h ^ c) * 0x01000193) mod 2^32
mix(z)        z = ((z ^ (z >> 16)) * 0x21F0AAAD) mod 2^32
              z = ((z ^ (z >> 15)) * 0x735A2D97) mod 2^32
              return z ^ (z >> 15)
stream(id, seed)   state = fnv(id + "." + seed as 8 hex digits)
next()        state = (state + 0x9E3779B9) mod 2^32; return mix(state)
below(n)      floor(next() * n / 2^32), for 1 <= n <= 65536
shuffle(a)    for i from len(a) - 1 down to 1: swap a[i], a[below(i + 1)]
code(id, seed, answer)
              h = mix(fnv("code." + id + "." + seed hex + "." + answer joined with "-"))
              character k (0 to 5) is "UDAB"[(h >> (2 * k)) & 3]
```

JavaScript multiplies with `Math.imul` and keeps values unsigned with `>>> 0`.

The code of a wrong answer is a valid code that the worker refuses. The page checks the answer itself first and shows the code only when the answer is right.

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

The task documents the facts of each round in this page. `tests/ctf/vectors.json` is a list of `{"id", "seed", "facts", "answer", "code"}` with at least 50 seeds a round, among them 0 and 2^32 - 1. The Python and JavaScript tests both read it.

### `settings.py`

| Call | Result |
| --- | --- |
| `parse(raw)` | `(Settings, None)` or `(None, (field, reason))`. `field` is a path such as `challenges[2].points`, or `""` for the whole file. Neither string repeats a value from the file. Both fit 26 characters a line on at most 2 lines. |
| `dump(settings)` | The canonical document as UTF-8 bytes, at most 2,048. `parse(dump(s))` equals `s`. |
| `Settings.replace(**changes)` | A new validated `Settings`, or `ValueError((field, reason))` |
| `Settings.points(id)` | The points, or `None` if the challenge is not selected |
| `Settings.rules()` | The scoring rules as `[[id, points], ...]` in the fixed challenge order, to compare with a season's frozen rules |

| Field | Accepted |
| --- | --- |
| `version` | `1` |
| `season` | As above |
| `mode` | `offline`, `phone` or `hotspot` |
| `site` | `https://`, a domain name with at least two labels, an optional port and a path of unreserved characters that ends in `/`. At most 80 bytes. No user name, query, fragment or IP address. |
| `ssid` | 1 to 32 printable ASCII characters without a space at either end. Refused without regard to case: names that start with two digits and `c3`, and `eduroam`, `freifunk` and `spacenet` anywhere in the name. |
| `channel` | `1`, `5`, `9` or `13` |
| `maxPlayers` | `1` or `2` |
| `inbox` | `acceptMessages`, a boolean, and `capacity`, 1 to 50 |
| `challenges` | 1 to 6 objects with a known `id`, each at most once, and `points` from 1 to 100. A challenge that is not listed is off. |

Every field is required. An unknown field, a field given twice, a number that is not a plain integer and a file over 2,048 bytes are errors. A UTF-8 byte-order mark at the start is allowed. A site whose host is `example` or ends in `.example`, `.invalid`, `.test` or `.localhost` parses, and `Settings.placeholder` is then `True`: phone mode is unavailable until it is replaced.

### `game.py`

Pure rules, with no import from the firmware. The caller supplies the store and the random numbers.

| Call | Result |
| --- | --- |
| `Game(settings, scores, rand)` | `scores` is the store's score interface below. `rand()` returns a 32-bit integer. |
| `join(nick)` | A session, or an error code |
| `end(sid)` | Frees the slot. Awards stay. |
| `seed(sid, id)` | The session's seed for that challenge, drawn on first use and kept until the session ends |
| `submit(sid, id, kind, value, now_ms)` | `kind` is `code`, `pick` or, for a live round, `solved`. Commits before it reports success. |
| `board(offset, limit)` | `(total, [[rank, nick, points], ...])` |
| `progress(sid)` | `[[id, points, done], ...]` for the selected challenges |

After three wrong submissions for one session and challenge, further ones are refused with `wait` for 30 seconds. Nothing else in the game depends on time.

## The service `ctf`

[IPC](ipc.md) carries at most 512 bytes a message. A request is a list: the operation, then its arguments. A reply is a dict. A refused request replies `{"err": code}`, with `code` one of `args`, `state`, `full`, `taken`, `nick`, `sid`, `off`, `wait`, `store`, `season`, `radio` or `unknown`. `wait` also has `ms`.

| Request | Reply |
| --- | --- |
| `["hello"]` | `v` (1), `state`, `why`, `mode`, `season`, `open` (admissions), `rev`, `players` as `[[sid, nick, points], ...]` |
| `["board", offset]` | `n`, `rows` with at most 5 entries |
| `["join", nick]` | `sid`, `nick`, `points` |
| `["list", sid]` | `ch` as `[[id, points, done, available], ...]` |
| `["round", sid, id]` | `seed` as 8 hex digits, `done`, `url` or `None` |
| `["cards", sid, id, page]` | `n`, `lines` |
| `["picks", sid, id, index]` | `n`, `prompt`, `labels` |
| `["code", sid, id, code]`, `["pick", sid, id, answer]` | `ok`, `new`, `points` (the player's total), `flag` when `ok` |
| `["text", id, "hint" or "lesson"]` | `text` |
| `["invite"]` | `on`, `qr`, `line` |
| `["admin", verb, ...]` | Controls only, see the worker's task |

`state` is `invalid` (settings, with the reason in `why`), `nostore`, `off`, `on` or `stopping`. `rev` changes with every award, session and settings change, so a view knows when to ask for more. The puzzle address is `site` followed by `#`, the challenge, `.` and the seed, for example `https://game.example/#lease.1a2b3c4d`. The nickname is never part of it.

The worker starts in `off` after every boot. Only Controls turns the game on, so nothing comes back by itself after a compliance stop, a crash or a power cut. **Stop CTF** closes admissions and listeners, releases the radio, checks that the access point is down, ends the sessions, replies with what it verified and then exits. Restarting is B on CTF Controls in the launcher, then Start.

Admin requests never come from the network. The badge's HTTP routes have no path to them.

## Frozen services

An app cannot write files. Two shell extensions write for it and check every value themselves. Like [`zeniba_wearer`](author-guide.md#the-wearers-profile-zeniba_wearer), each puts an object into one instance's module cache after `start()` has returned and then posts `EV_STORE` (`0x4230`), with 0 as its argument. Apps are cooperative here as everywhere in V1: the rules below stop mistakes and nosy visitors, not a hostile app.

Calls run on the caller's core and hold one lock. A write returns after the file system has committed it. Errors are `OSError`, and nothing has changed after one unless the call says so.

### `zeniba_ctfstore`, for the worker of the package `ctf`

| Call | Result |
| --- | --- |
| `settings()` | `(raw, token)`: the bytes of `/system/apps/ctf/settings.json`, or `None` if there is no file. After an interrupted save this is the complete old or new document. |
| `save_settings(raw, token)` | Replaces the file and returns a new token. `OSError(ESTALE)` if the file is not the one the token names. At most 2,048 bytes of UTF-8 JSON with an object at the top. |
| `season(name)` | `{"rules": [[id, points], ...] or None, "players": [[nick, [id, ...]], ...]}` |
| `award(name, rules, nick, id)` | `True` for a new award, `False` for one that exists. The first award of a season stores its rules. `ValueError` if they differ later, `OSError(ENOSPC)` when full. |
| `reset_season(name)` | Deletes that season's awards and rules |
| `mail_append(note, contact, sid)` | `True` when stored, `False` if this submission ID is stored already, `OSError(ENOSPC)` if the mailbox is full |
| `mail_limit(accept, capacity)` | Sets what `mail_append` accepts. A lower capacity discards nothing. |

Limits: 8 seasons, 64 players a season and 6 awards each. The scores are in `/zeniba/ctf/` on the private volume.

### `zeniba_mailbox`, for the foreground of the package `citizen`

| Call | Result |
| --- | --- |
| `unread()` | The number of unread messages. Needs no unlock. |
| `watch()`, `unwatch()` | Arms or cancels one notice. `EV_MAIL` (`0x4231`) arrives once when the count differs from its value at `watch()`, and at once if it changed before. |
| `has_pin()`, `unlock(pin)` | `unlock` returns 0 when open, or the milliseconds until the next attempt is allowed, or -1 for a wrong PIN |
| `lock()` | Always safe |
| `list(offset, limit)` | Newest first, `[[mid, unread, has_note, has_contact], ...]`. Needs the unlock, as do the calls below. |
| `read(mid)` | `(note, contact)`. Changes nothing. |
| `mark(mid)`, `delete(mid)` | Commit, then return |

The PIN is 4 to 8 presses of UP, DOWN, A and B, passed as a string of `U`, `D`, `A` and `B`. The wearer sets it on the Settings page **Citizen inbox**, which asks for the old one first. The badge stores a salted hash. Five wrong attempts in a row lock the inbox for 5 minutes, and the count survives a reboot. A forgotten PIN can only be reset together with deleting all messages, after a confirmation. HOME, sleep, USB mode and the end of the instance lock the mailbox in the firmware, whatever the app does.

A message is at most 280 bytes of note and 120 of contact. Control characters other than a line break in the note are refused before anything is written.

## Tasks

Branches are `ctf/CTFnn-name`. Follow the [delegated implementation](../AGENTS.md#delegated-implementation) workflow. "Badge" in the last column means that host tests finish the task and the named evidence stays open.

| ID | Needs | Owns | Done when |
| --- | --- | --- | --- |
| CTF00 | - | These two pages | Reviewed and merged |
| CTF01 | - | `rounds.py`, `vectors.json` | Every seed in a large sample has exactly one answer, `solve` finds it, and both Pythons match the vectors |
| CTF02 | - | `settings.py`, `docs/ctf-settings.example.json` | Every rule of the table has an accepting and a refusing fixture on both Pythons |
| CTF03 | CTF01 | `apps/ctf/www/` | The JavaScript matches the vectors, and the three rounds can be solved by touch with no request after loading |
| CTF04 | CTF02 | `game.py` | Two sessions, repeats, stale sessions, mix-ups, a full store and ranking with ties are covered |
| CTF05 | - | `zeniba_ctfstore.py` without mail, `tufty2350-ctf-badge` | Power cuts at each write leave an old or new document, and the image audit passes with V1 unchanged. Badge: flash pauses. |
| CTF06 | CTF05 | `zeniba_mailbox.py`, the mail calls, the Settings page | The storage cases of the [design](ctf.md#storage-and-acceptance) pass on the host |
| CTF07 | CTF01, CTF02, CTF04, CTF05 | `worker.py`, `app.json` | The offline and phone modes run under the real shell with two clients |
| CTF08 | CTF07 | Controls | Each wearer action of the design works from the buttons, with confirmations |
| CTF09 | CTF07 | Citizen's CTF view, invitation and leaderboard | The existing Citizen checks still pass, and an unavailable worker shows a message |
| CTF10 | CTF06, CTF09 | Citizen's envelope and inbox | Hide, HOME, timeout and app switch leave no message text behind |
| CTF11 | - | HTTP subset image, measured | Flash and SRAM figures against the reserve. No radio yet. |
| CTF12 | CTF11 | Radio binding in `tufty2350-ctf` | The open items of `znet_radio_lifecycle.h` are closed or named as gates. Badge: H02. |
| CTF13 | CTF12 | Event radio profile | Rates, interval, width and power are set through the driver and read back. Badge: independent capture. |
| CTF14 | CTF03, CTF06, CTF07, CTF11 | Badge-hosted pages, join, phone rounds, leaderboard, visitor form | Bounded requests on the host transport, with slow and repeated ones. Badge: phones. |
| CTF15 | CTF14 | Partial Delivery | A standard HTTP client solves it across an edition change |
| CTF16 | CTF11 | Datagram API, Relay Desk | Measured socket budget. A reference client recovers the omission and real loss. |
| CTF17 | CTF16 | Split Jurisdiction | A standard DNS client can follow the hierarchy, and every answer stays on the badge |
| CTF18 | CTF08, CTF10 | Bench and rehearsal procedure | Numbered steps for the maintainer, with the evidence each gate needs |
