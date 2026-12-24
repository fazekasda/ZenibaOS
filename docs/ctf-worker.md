# CTF worker (CTF07)

[`apps/ctf/worker.py`](../apps/ctf/worker.py) is the IPC service `ctf` of the [Model Citizens CTF](ctf.md). It joins the [rules](ctf-game.md), the [rounds](ctf-rounds.md), the [settings](ctf-settings.md) and the firmware's [store](ctf-store.md). The [contract](ctf-interfaces.md#the-service-ctf) defines its requests. This page adds what the authors of its clients and of the hotspot need to know.

It plays the offline, phone and hotspot modes. The badge's own network and its web server are in [`web.py`](../apps/ctf/web.py) and have [a page of their own](ctf-web.md). The [live rounds](ctf-live-rounds.md#worker-and-page-ctf25) are played in hotspot mode on an image with `znet.udp_listen`; otherwise they are listed as not available. [`live.py`](../apps/ctf/live.py) has their sessions' secrets, the three UDP ports and the relay's streams. Everything here was tested on the host. Nothing has run on a badge.

[CTF Controls](ctf-controls.md) is the wearer's app in the same package. Only it gets a ticket, so only it can start a game.

## States

| `state` | `why` | What happens next |
| --- | --- | --- |
| `nostore` | `waiting for the store`, `reading the settings`, `reading the scores` | Passes in a moment, at every start and after a save or reset. In an image without the store the first one stays. |
| `nostore` | `cannot read the settings` | Stays. The worker has tried four times, one or two seconds apart, because `ENODEV` can also mean that memory ran out. |
| `nostore` | `other scoring rules` | Stays. Something else wrote the season during a game, and the game has ended. |
| `invalid` | `no settings.json`, `larger than 2048 bytes`, or the field and reason from `settings.py` | Stays until the file is corrected over USB and the badge restarts |
| `off` | `cannot read the scores` | The season is damaged or cannot be read, after four tries or at a `start`. Controls can start again, reset the season or save another season name. |
| `off` | `starting the hotspot` | Passes within a minute. `start` has not replied yet. |
| `off` | `the radio refused`, `the radio failed, the USB log says why`, `the network did not start`, `the server did not start`, `cannot read the pages`, `badge.js is missing` or another file, `the radio did not go down` | A start of the hotspot failed. Controls can start again. |
| `on` | `the hotspot went down` | The network ended during the game. Admissions are closed and phones cannot reach the badge. Nothing starts it again: stop the worker, start it with B and select Start. |
| `off`, `on` | Empty | |
| `stopping` | Empty | The hotspot is being taken down, for about three seconds at most. The other modes stop within one callback, so nobody sees this state there. |

`hello` works in every state. Without valid settings its `mode` and `season` are `None`.

## Notes for every client

- Get a token from `lookup("ctf")` and send every request to it. After a restart the old token is `MISSING`, so a session ID never reaches a later game. The first session of every run has the ID 1.
- `busy` as a reply to any request means that nothing has changed. The one exception is a `join` that runs out of memory: with 16 idle nicknames the game may have forgotten them, their wrong tries and waits included. Send the same request again after a second. It is the answer when memory runs out, when an award for this challenge is being saved, and for changes in Controls while a save, a reset or a start is under way.
- The reply to a right answer, to `save`, `reset` and `start` waits for flash. Flash takes time, and so does a repeated step after memory ran out, so give these requests a timeout of 10 seconds or more. A request that timed out can be sent again: a solved challenge is then `ok` with `new` false.
- `rev` changes with every join, end, award and state, with the draft, with `open` and `accept`, and with a refused `start` that changes `why`: one refused with `store` or `season` gives its reason, and one refused with `dirty`, `busy` or `radio` clears an old reason of the hotspot. A wrong answer does not change it.
- `board`, `join` and every request with a session ID are answered with `state` unless a game is on. `text` works always.

### Citizen (CTF09)

- `join` needs open admissions and is refused with `state` otherwise.
- If the reply to `join` is lost, `taken` is the answer to the next try. The session is in `players` of `hello`, with its ID, so a client can go on with it. A client that was replaced finds its session the same way.
- A wrong answer is `{"ok": False, "new": False, "points": total}`. The fourth try after three wrong ones is `wait` with `ms`.
- `store` and `full` after a right answer mean that there are no points. After `store` the award may still be on flash. The same answer is then `busy` until the worker has read the season again, which it tries every 5 seconds, and after that either a repeat or a new award.
- `invite` has `on` only in phone and hotspot mode, during a game and with open admissions. In hotspot mode `qr` is `http://192.168.4.1/` and `line` is `192.168.4.1`. A phone can open it only inside the badge's network, whose key is in `key`. In phone mode `qr` is the address of the page without a seed, and `line` is the same without `https://`, or `scan the code` if it is longer than 52 characters. Otherwise `on` is false, `qr` is empty and `line` says why.
- A page or picture index outside the round is `args`. Get the number of pages from `n`.

### Controls (CTF08)

[CTF Controls](ctf-controls.md) follows these.

- Every verb is `denied` without a valid ticket, whatever the state, also a verb that does not exist.
- `ready` has the rows `Settings`, `Changes`, `Scores`, `Mode` and `Rounds`, and only the first without valid settings. In hotspot mode an image with a working radio adds `Radio`, which is not `ok` after the network went down or did not go down. They describe the saved settings and not the draft. `Rounds` is not `ok` if the settings select only live rounds. `start` does not refuse this.
- `set` with a value that the settings refuse is `args`, and the draft stays. That includes setting the last challenge to 0. To exchange the only challenge, add the new one first.
- `save` goes to the store also without a change, so it notices a file that was edited meanwhile. An unchanged file is not written.
- After `save` and `reset`, the worker reads the file and the season again and replies then. It does the same after `store` because of a changed file or an uncertain write. For other errors the draft is kept. After such a reply, get the state from `hello`: the new file can be `invalid`.
- These two and `set`, `revert` and `start` are `busy` until that reply, although `state` is `nostore` while the worker reads. A client whose `save` timed out can send it again: `busy` means that the first one still runs. `get` and `site` answer `state` in that time.
- In hotspot mode `start` replies once phones can connect, or once the radio is down again after a failure. That usually takes a few seconds. If the radio keeps refusing it can take half a minute. `hello` works meanwhile. To give up, send `stop`.
- `start` is `busy` if the radio did not answer in time, and `Mode` in `ready` then says `the radio is busy`. Send it again.
- `start` checks in this order: `dirty`, `radio`, then the season: `store` if it cannot be read, `season` if its rules are others. `reset` with the season's name removes the old rules and scores. A new season name keeps them. `reset` is `dirty` while the draft is not saved, because the draft would be gone.
- `accept` in `get` is the draft in `off` and the running game's own value in `on`. It goes back to the saved one at the next start.
- `key` and `open` with `True` answer `radio` once the network went down.
- `stop` in hotspot mode can take three seconds, so give it a timeout of 5 or more. A field that is false in its reply means that this part was not seen to end, and `why` names it. The worker exits then too, and the firmware takes the network down with it, but nobody has checked that. A second `stop` during the first gets the reply, and the first gets `busy`.
- `stop` does not wait for the store. An award that the store has not begun is dropped. The client gets `PEER_GONE` and can send the answer again in the next game.
- In `nostore` only `ready` and `stop` work, once a save or reset is over.
- With a season that cannot be read, the state is `off`, the row `Scores` is not `ok`, and `why` is not empty. `start` reads the season again and answers `store` while that fails. `reset` deletes a damaged record. The reason goes away with the next season that can be read.

## Inside

The worker does three things, all in callbacks: it answers a request, handles an event of the store, or runs its timer once a second. It uses two of its eight operation entries, for the service and the timer. In hotspot mode it uses up to three more: one for the network, one for a short timer while a reply is being written, and one for the timer of a relay stream.

Work for the store is a list of jobs, and one job at a time has a request there. A job stays in the list until its reply is sent. If a step raises for lack of memory, the job repeats that step at the next tick. A late, doubled or lost event changes nothing, because the result is taken once and the timer looks for it, too.

Replies are made before the state changes, also the one to a wrong answer, which counts as a try. A request that runs out of memory is therefore `busy` and can be repeated. Apart from the `join` above it has changed nothing. Keep this order in new requests.

MicroPython leaves out the arguments of an exception that it raises without memory. The worker takes every exception without arguments for that. All other exceptions are defects and end it.

One case remains. A request is decoded before the worker's handler is called. If memory runs out there, the worker stops, as any IPC service in V1.

### The volumes

All imports are at the top of the module, and the only later one is `import zeniba_ctfstore`, which the module cache answers. Do not add an import inside a function, a `_zeniba.read` or a call in `os` that takes a path. This holds for the private volume too: core 0 works on both, and neither has a lock. The tests mount both volumes through layers that record every call made by the worker after its `start()` has returned, found or not. Every case ends by checking that there was none.

### The hotspot

The start and the stop of the network are jobs like those of the store. A step that has to wait is made again later, and `stop` drops a start that is under way. `web.py` decides from `znet.info()` whether the network is up or down. [Its page](ctf-web.md) describes the steps. `Worker.playable()` says which challenges can be played. The last step of the start opens the ports of the live rounds, and every end of the hotspot closes them. One callback takes at most 4 datagrams, and then the web server goes on.

`mail_limit(accept, capacity)` is called at the start of a game and after `accept`, if the store has it. The store has had it since CTF06 ([mailbox](ctf-mailbox.md)). A visitor's message from the [web server](ctf-web.md#messages) is a job that calls `mail_append`, at most one at a time. No IPC request leaves a message.

## Size and memory

| What | Figure |
| --- | --- |
| `worker.py` | 30,923 bytes, limit 65,536 |
| `web.py` | 23,996 bytes, limit 65,536 |
| `live.py` | 8,607 bytes, limit 65,536 |
| Largest reply | 288 bytes as sent today (`get`), 321 with every string at its limit (`picks`), limit 512 |
| Loaded modules of the package | About 95,000 bytes |
| A full season of 64 players, two sessions and all their phone rounds | 51,000 bytes |
| The live rounds and the stream of one session | About 1,800 bytes |

The memory figures are from the 64-bit test port and vary by a few hundred bytes. The build prints them to the console and leaves them out of its output, which is the same in every build. The badge's words are half as wide, so less is expected there. The worker has no heap of its own: both instances and the shell share one of 8,259,072 bytes in the PSRAM ([limits](author-guide.md#limits)). The CTF worker takes about 1.8% of it by the figures of the test port.

The facts of a round are made once for each session and challenge, for its cards, its picks and its first answer. They and the pages of `cards` and `picks` are kept until the session ends.

## Tests

```sh
nix build -L .#checks.x86_64-linux.ctf-worker-tests
```

- [`test_worker.py`](../tests/ctf/test_worker.py) runs the worker under the real shell with the real store on the fake flash. Two players play at once. It covers every request and verb in every state, each error of the store at each point, a changed or damaged settings file, lost and doubled events, clients that vanish, USB disk mode, malformed requests and the size of every reply. The players share one client, because the badge has one foreground.
- [`test_web.py`](../tests/ctf/test_web.py) does the same for the hotspot mode, see [there](ctf-web.md#tests).
- [`test_worker_memory.py`](../tests/ctf/test_worker_memory.py) plays a whole game again and again. The worker's calls find a heap with only a few bytes free, from none up to where nothing fails any more: first requests and events, then the events alone. The replies must be those of a game without shortage, there must be one game, and the state after a `busy` must be the state before it.
- [`test_live_memory.py`](../tests/ctf/test_live_memory.py) does the same for the live rounds. It first makes the calls on the path of a datagram and of a request fail one at a time, and says what has to hold after each, then plays datagrams, routes, the stream and an answer with 0 to 40 KiB free. [`live_memory_mutants.py`](../tests/ctf/live_memory_mutants.py) plants its defects.
- [`test_worker_mutants.py`](../tests/ctf/test_worker_mutants.py) and [`worker_memory_mutants.py`](../tests/ctf/worker_memory_mutants.py) plant one defect at a time and require the tests to fail for its reason.

## Open badge evidence

None of these has been measured.

- **Load time.** The shell waits 1 second (`WORKER_START_MS`) for the worker's `start()`. A slower load can meet the shell's own work on the public volume, as described [in the contract](ctf-interfaces.md#frozen-services). Measure with an empty and with a full public volume, at boot and with B.
- **The slowest round.** The `cache` round of seed 2340477782 draws the most random numbers. `rounds.cards()` takes about 20 times as long for it as for another seed: 3 to 11 ms against 0.14 to 0.6 ms on the test port, depending on the clock of the desktop computer. On the badge the first of `cards`, `picks` and an answer makes the round, and the worker answers nobody else meanwhile.
- **Two cores.** On the host the shell and the worker take turns. On the badge they run at once without a lock.
- **Flash pauses.** An erase stops core 1. Measure `hello` during an award and a save.
- **Memory.** Free heap with Citizen in the foreground, a full season and two sessions, and again after an hour of play.
- **Stop.** The time from `stop` to the exit, and that B in the launcher starts the worker again.
