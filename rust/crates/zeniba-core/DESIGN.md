# zeniba-core: shared rules

These rules hold for every structure in this crate. New ways of communication follow them.

## Shape

- A structure is a state machine with `&mut self` methods. It has no clock, waker, lock or allocator, and no `unsafe`.
- Time comes in as `Time`, milliseconds since start. Only `input` takes microseconds, `input::Micros`, for its edges. Only `expire`, the calls that set a deadline and the calls that must refuse a late one, `take` and `reply`, take it.
- The board puts the structures behind a lock that both cores use. Every method does a small, fixed amount of work and copies little.
- All sizes are constants. All storage is inside the structure, and `new` is `const`. Large contents are the exception: the owner lends their memory to `new`. Calls that touch lent memory must not run while a flash write makes PSRAM unavailable, nor from interrupt code. How long a copy of 512 bytes from PSRAM takes under the lock is not measured yet.
- Nothing panics or loops without an end, whatever the arguments are.

## Identities

- `Slot` names one of the `PROCESSES` places. `Generations` issues a `ProcessId` for a slot. Generation 0 does not exist. The counter skips it when it wraps.
- Per-process state lives in `PerProcess`. It is the only place that compares generations. Every public method that names a process or an id goes through it and returns `Stale` for an ended process. `start` is the exception: it trusts its caller to pass a fresh id.
- `Generations` is the only source of ids, and an id is never passed to `start` twice. A new table restarts its sequence numbers, so ids of the first life would match again.
- The supervisor calls `Ipc::start` for a new process and `Ipc::close_all` when it ends. They call every part, and nothing else can. Nothing replaces a part of `Ipc`, because a new part does not know the live processes. `start` returns `Busy` until the old process is closed. A stale `close_all` changes nothing.
- Entries that come and go live in `table::Table`. Its key holds the index and a sequence number, so a key of a freed entry is `Stale`. An id is a `ProcessId` and such a key.
- A method on something that two processes can name takes the caller and checks it. The server of a request learns its `RequestId`, so `take_reply` and `cancel` are refused to all but the client, and `reply` to all but the server.

## Endings

- What is opened ends exactly once: by its result, by `cancel`, or with its process.
- A caller that brings something too late gets `Stale`. It then releases what it brought.
- When a result that nobody took is thrown away by `cancel`, `cancel` returns it.
- `Operations::close_all` returns the results that nobody took, and the caller releases what they refer to. Timer marks and events hold nothing, so their `close_all` just drops them. A structure whose entries own shared memory frees it or hands it back when a process is closed.

## Wake-ups

- A method that may let a process go on returns a `WakeSet`. The caller wakes those processes.
- A woken process looks again. So an extra wake-up is harmless, and a method never has to know whether the process waits.
- A wake-up that arrives between a process's check and its sleep must stay pending. The board sees to that.

## Full queues

- A bounded queue refuses with `Busy`, and a table of things that the caller holds with `Limit`. Nothing that was accepted is pushed out.
- An event that the queue refuses is also counted (`Events::dropped`).

## Operations and timers

- The board reads `next_deadline()` again after `once` and `every`, because the new timer may be the earliest.
- An operation holds a result of a status and two words. The table never reads the words.
- A due timer is marked, not queued. A late periodic timer is marked once and keeps its phase. A periodic timer ends when its next time cannot be written in a `u64`.

## Requests

- A process has one name at most and `OPEN_REQUESTS` request records of its own. No process can use up the records of another.
- The bytes of requests and replies, 8 KB, are not inside the structure. The owner lends them (`RequestValues`), so the board can put them into PSRAM. Each record has its own place there. A call copies at most 512 bytes under the lock.
- An ending stays in its record until the client takes it. No queue holds it.
- Requests and replies are bytes that the table never reads, so a request owns nothing. `close_all` and `cancel` drop it and return nothing. A handle in the bytes gives no right and keeps nothing alive.
- `take` and `reply` refuse a request whose deadline has come, but only `expire` ends it, because it returns the wake-up. The board calls `expire` at `next_deadline()` and reads that again after `request`.
- A dead server's requests end with `PeerGone`. A dead client's are dropped, and a late `reply` gets `Stale`.

## Topics

- A name has one publisher at a time and one value. A second publisher gets `Busy`. The value lies once, in the place of the topic in its publisher's part of the values. Reading copies it.
- The value goes with its publisher. Each subscriber is told once.
- A process publishes 8 topics and has 8 subscriptions.
- The values, 16 KB, are not inside the structure. The owner lends them (`TopicValues`), so the board can put them into PSRAM. The records stay inside. A publish or a take copies at most 512 bytes under the lock.
- A subscription holds a name, not a topic, so it can come before the topic and outlives a publisher.
- News is not queued. A subscription remembers the sequence number that it saw and whether it owes a loss.
- `take` serves the subscription with news that has waited longest for its turn.

## Pool

- Streams and shared buffers keep their bytes in the `Pool`. The owner lends its memory, up to 768 KB, which may be PSRAM. The page links and counts, about 1.6 KB, stay inside.
- A block is a chain of pages of 1 KB that need not lie side by side. It is read and written by offset, never by address.
- Streams have 192 KB together. Shared buffers have 512 KB together and 256 KB for each process that made them.
- A new block holds old bytes, maybe of another process. Nobody may read what was not written since.
- A block is not `Clone`. The record that owns it frees it on every way out.

## Streams

- A stream has one writer and one reader process and 4 to 64 KB. The creator holds one end and offers the other to a named process. The handle gives that process the end, once. To anyone else it gives nothing.
- A write or a read copies at most 512 bytes. A process waits only after `Busy`, which means full or empty.
- The writer is woken by a read from a full stream and by the end of the reader of a full stream. The reader is woken by a write to an empty stream and by the end of the writer on an empty one.
- A closed writer leaves its bytes and then the end. A dead writer leaves its bytes and then `PeerGone`. An ended reader frees the memory at once.
- An offer that nobody accepted ends with its creator. An offer to a process that dies counts as a dead peer.
- The creator withdraws an offer that nobody accepted, which frees the stream at once. A sender does so when the request that was to carry the handle fails.
- A creator that writes, closes and exits before the peer accepted takes its bytes with it. So a sender has to live until the peer has its end.
- A process holds 8 ends at most, its own offers included. So 32 records always suffice.

## Shared buffers

- The creator writes a buffer from the start, in pieces of at most 512 bytes, and seals it. Then nobody writes. Reading and granting need a sealed buffer, so nobody sees a buffer that changes.
- The length is what was written. A block holds old bytes of others past it, and no call reads them.
- Each process has its own handle. A grant names one process, which accepts it once. Made-up bytes give nothing. A grant ends with the process that made it and with the process that it names. The one who made it can withdraw it while it waits. After that it gets `Busy` while the peer holds the buffer, and `Stale` once the peer has closed it.
- A process has 16 handles at most, its waiting grants included. So 64 records always suffice.
- The buffer is freed with its last handle. Its pages count against the process that made it and against the 512 KB of all buffers until then. If that process dies first, only the total counts them.
- A read finds its offset by walking the pages from the first, up to 255 steps, so a reader takes pieces of some hundred bytes.
- Nothing waits, so buffers wake nobody.

## One lock

- `Ipc` holds requests, topics, streams, buffers, the pool, operations, timers and events. The board puts it behind one lock. `Ipc::next_deadline` and `Ipc::expire` cover the requests and the timers. Operations have no time limit. It takes 13,984 bytes of SRAM on the badge, of which buffers are 4,112 and topics 2,888, and 8 KB of request bytes, 16 KB of topic values and the pool in lent memory.
- The longest copy under the lock is 512 bytes from or to lent memory. A read or write of a buffer also walks up to 255 page links, which lie in SRAM. `close_all` copies nothing from lent memory: it frees up to 32 streams and 64 buffers in a constant time each, and looks through the handle table once for each handle that it drops, some thousand steps.
- A copy of 512 bytes between PSRAM and SRAM is 1024 clocks of data on four lines, about 14 microseconds at 75 MHz, plus the cache misses. So the other core waits some tens of microseconds at most, which is small against a frame of 16 ms. These are estimates, not measurements. If a badge shows more, the pool is the part to give its own lock.

## Health

`health` holds the rules for a system that fails. The shape above applies, without processes or wake-ups.

- `record` is the crash record: 128 bytes with a checksum. The board writes it in a fault or panic handler and reads it once at the next start.
- Decoding refuses everything but a whole record, because the memory may hold anything after power on.
- `heartbeat` says which parties have been silent too long. The watchdog is fed only while there is none.
- `boot` counts starts that did not run for a minute. Three in a row make a safe start.

## Processes

`supervisor` decides which processes live. It holds no VM. Its inputs are calls, those that start or measure a span of time take `Time`, and each answers with up to 4 `Order`s that the owner carries out in their order. An input about an ended process gets `Stale`. One that comes too late for the state of its process changes nothing. Only `dropped` refuses that, because it closes things.

| State | Leaves it by |
| --- | --- |
| Empty | a start: Starting, `Load` |
| Starting | `loaded`: Running. A failure, Home, stop or replacement: Ending, `Drop` |
| Running | The program ends, Home, stop or replacement: Stopping, `Exit`. A failure: Ending, `Drop` |
| Paused | As Running. It is Running with a page over it, and `resume` ends it |
| Stopping | `exited`, a failure, or 500 ms through `expire`: Ending, `Drop` |
| Ending | `dropped`: Empty. Only here `Ipc::close_all` runs |

- **Slots.** One foreground process, two background processes and the REPL.
- **Start.** A foreground start over a process ends that one first. The new app waits and starts from `dropped`. One app waits at most, the last one asked for. A background start needs a free slot.
- **Memory.** `new` takes what the arenas of the apps may take together. The REPL's 512 KB are outside that and always free. A start that does not fit is refused with both numbers, and nothing changes. A replacement gets the memory of the process it replaces. Until that one is gone, the larger of the two counts against a background start.
- **`on_exit`.** A running process gets `Exit` and 500 ms. It gets none after a failure, a full arena or "not responding", and none before it is loaded. `finished` is about the program and `exited` about `on_exit`, so a program that has ended does not take its `on_exit` with it. What `on_exit` does, raising too, does not change why the process ended.
- **Home.** It ends the foreground process, closes the error page and forgets the waiting app, in every state. It leaves the background processes alone.
- **Pause.** The display task asks for it, one process at a time. It belongs to the process: a process that ends under a page is not resumed, and the next one is not paused. `Exit` ends a pause.
- **Not responding.** Only the foreground process, after 5 s of slices without a sign of life: a `present`, an event or a wait. A background process may compute as long as it likes, and so may the REPL. Wait starts the 5 s again. A pause or a sign of life does too, and the latter takes the page away, also while a pause is pending.
- **Failing.** An owner that still has to write what a program says about its failure calls `failing` first. The failure counts then, and whatever asks the process to end from there leaves it a failure. `finished` ends the process, and so do a second Stop and 500 ms. It gets no `on_exit`, and the owner runs it on, also out of a pause.
- **Failures.** A failed foreground process gets an error page with Restart and Close, unless another app waits for its place or Home was pressed. A failed background process gets a notice. Neither happens after Stop on "not responding", which the wearer chose. The REPL gets neither. The owner releases the results of `Closed` before it carries out the orders of `dropped`.
- **Three failures.** 3 failures of one app within 10 minutes make the system stop starting it by itself. A failure counts from when it is reported. A start by the system that waits for the foreground is checked again before it loads. The notice comes once for each time the app is given up, with the next `dropped` of a process of it. It does not come with a `dropped` after which a new start of it by the wearer follows at once: when that one loads there is no notice, and else it comes with its `dropped`. A start by the wearer is never refused for this. When it has loaded an app that was given up, that app's failures are forgotten. 8 apps are remembered. A new one takes the place of the one that was quiet longest, of those not given up if there is one.
- **Pages.** Each has a serial. An answer with another serial gets `Stale`.

Loading has to come to an end, which the loader guarantees. A job that a process waits for is a sign of life, which the executors report. The slot says what `Load` loads: `App(0)` of the REPL is not a number that no app may have.

The owner keeps the VM, the arena, the text of the last error and the names of the apps. It reads `next_deadline` of the supervisor and of `Ipc` after each call, and sleeps until the earlier one.

| Task | Uses |
| --- | --- |
| RS32, the loader | `App` numbers for folders, `Order::Load`, `loaded`, `finished` with `Broken` or `NoArena`. Loading ends |
| RS33, the modules | `slice` for `present`, events and waits, `start` with `Place::Background` for a manifest, `stop` |
| RS38, leases | `Order::Drop` and `dropped` to take devices back |
| RS80, the executors | All orders, `exited`, `slice` also during a job, `pause`, `resume`, `answer`, `home`, `expire` |
