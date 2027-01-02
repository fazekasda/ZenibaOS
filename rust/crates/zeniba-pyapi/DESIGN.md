# How to write a module

A module is an inline Rust module with `#[py_module]`. The macro writes its table and the text of its `.pyi` stub. It is listed once in `modules!` in `src/lib.rs`. The names of modules, members and types are static names of the VM: a new one goes into the list `own` of `static_names!` in `zeniba-py/src/names/mod.rs`. The rules behind all of this are in `zeniba-py/DESIGN.md`.

```rust
/// What the module is for.
#[py_module(name = "example")]
pub mod example {
    use core::num::NonZeroU64;
    use zeniba_py::bind::{Buffer, Callable, Count, Py, Str, Waits, Writable};
    use zeniba_py::handle::{Handle, NewHandle};
    use zeniba_py::{Error, Fault, Value};

    #[py_const]
    const LIMIT: i32 = 4;

    #[py_enum]
    pub enum Mode { Off, On }

    /// A plain function. It may borrow from the arena and cannot reach the host.
    #[py_fn(keywords)]
    pub fn count(text: &str, #[py(default = Mode::On)] mode: Mode) -> u32 {
        // ...
    }

    /// A function that asks or changes the host takes `Py` first.
    #[py_fn]
    pub fn send(py: Py, topic: Str, data: Buffer) -> Result<(), Fault> {
        let (host, (topic, data)) = py.commit_with::<MyHost, _>((topic, data))?;
        host.send(topic, data);
        Ok(())
    }

    /// A type of handles. Python sees no fields.
    #[py_class(kind = 1, name = "file")]
    pub struct File;

    /// Opening: the handle takes its memory, then the host opens.
    #[py_fn]
    pub fn open(mut py: Py, path: Str) -> Result<NewHandle<File>, Fault> {
        let handle = py.new_handle::<File>()?;
        py.commit_open(handle, path, |host: &mut MyHost, path| host.open(path))
    }

    /// A method. `close`, `with` and `repr` are there without one.
    #[py_method(File)]
    pub fn readinto(py: Py, this: Handle<File>, to: Writable) -> Result<Count, Fault> {
        let (host, to) = py.commit_into::<MyHost>(to)?;
        Ok(Count(host.read(this.number(), to)))
    }

    #[py_getter(File)]
    pub fn size(mut py: Py, this: Handle<File>) -> Result<Value, Fault> {
        let size = py.ask_as::<MyHost>()?.size(this.number());
        py.value(size)
    }

    /// A function that waits: a first part that starts, a second that finishes.
    #[py_method(File, finish = flushed)]
    pub fn flush(py: Py, this: Handle<File>) -> Result<Waits<(Handle<File>,)>, Fault> {
        let operation = py.commit::<MyHost>()?.start_flush(this.number());
        Ok(Waits::new(operation, (this,)))
    }

    #[py_finish]
    pub fn flushed(py: Py, ok: bool, this: Handle<File>) -> Result<(), Fault> {
        // ...
    }

    /// A function of Python that the host keeps and calls later.
    #[py_fn]
    pub fn scan(py: Py, name: Str, found: Callable) -> Result<(), Fault> {
        py.commit_callback(found, name, |host: &mut MyHost, number, name| {
            host.scan(name, number)?;
            Ok(None)
        })
    }

    /// One handler, which a second call replaces.
    #[py_fn]
    pub fn on_exit(py: Py, function: Callable) -> Result<(), Fault> {
        py.commit_callback(function, (), |host: &mut MyHost, number, ()| {
            Ok(host.on_exit.replace(number))
        })
    }
}
```

## Rules

- **Change the host last.** A step runs again after a collection. Make everything that needs memory before `commit`, `commit_with`, `commit_into`, `commit_filling`, `commit_open` or `commit_callback`; the types refuse the other order. A result of a function with `Py` needs no memory, or was made before.
- **Ask freely.** `ask`, `ask_as` and `ask_with` change nothing.
- **Be short.** A function runs at most 5 ms. Longer work waits.
- **A stale number is the host's to see.** A closed handle raises `OSError` by itself. The host answers `Err` for one whose object is gone.
- **A closed handle ends its operations.** The host still delivers a result for an operation on it.
- **A view of a shared buffer** comes from `py.shared_view(&handle, len)`, which keeps the handle alive. For a new handle, make it before the host opens the buffer.
- **A kept function.** The closure of `commit_callback` returns `Ok(None)` to keep one more function, or `Ok(Some(old))` to forget the one that it replaces. After `Err` nothing is kept. When the host is done with a function, `py.commit_release(number)` forgets it. No planned module opens a handle and keeps a function in one call: give the handle a method that takes the function.
- **A getter only reads.**
- **A class of another module** is named with `#[py_class(module = "m", name = "x")] use super::m::X;`.
- **Errors** are `Error` values: return `Err` or `Result`, and never panic.

## A process

`runner::Runner` owns the VM of one process and says what each slice showed. An owner (`owner::Owner`, see "Owners") has the runners and carries out the orders of the supervisor of `zeniba-core`, which is in a task of its own.

| Order | Owner |
|---|---|
| `Load` | A new arena, stack, frames and `ProcessHost`, then `Runner::new`. An error goes to `finished`. |
| `Pause`, `Resume` | Calls `slice` or does not. |
| `Exit` | `Runner::exit`, before the time of the order. After `false`, or at that time or later, it says `exited`, else it slices until `Turn::Exited`. |
| `Drop` | Drops the runner, then says `dropped`. |

| Turn | Supervisor |
|---|---|
| `Loaded` | `loaded` |
| `Failing` | `failing`, then slices on, also out of a pause |
| `Ran` | `slice` |
| `Waits` | `slice` with `Slice::Alive` |
| `Finished` | `finished` |
| `Exited` | `exited` |

`slice` runs the program for the fuel it is given, so a stop takes effect between two slices wherever the program is. Loading goes one step at a time, so that a failed load is `Broken` and not `Exception`. A failure is told twice. `Failing` comes first, so that it counts as a failure whatever asks the process to end from then on. The traceback is then written in slices, `Finished` follows it, and its last 512 bytes stay for the error page, from a whole character.

**The lock.** All processes share one `Ipc` behind a lock. The runner reaches it through `Platform::ipc`, before and after the program runs and never while it runs, so one process does not hold the others up for a slice. What is given to it is short: no call into Python, no allocation in the arena and no copy of more than a few hundred words, except one message of 512 bytes or one piece of a stream. A module keeps the same rule. The task of the supervisor takes the lock itself for its calls.

`zeniba-host` runs an app with both of its programs on two `Owner`s in `sim`, as the badge does, in virtual time that goes on by a fixed step at each reading of the clock. Its tests in `tests/apps` compare what they write.

**`on_exit`** is the last call of the VM (`Vm::end_with`). It starts as soon as the top frame lets a call in, also over a callback that hangs, then drops every frame and any exception that is not handled yet. So a program that catches everything cannot keep it from running, one that has used all its frames or its stack cannot either, and nothing wakes again. The supervisor's time limit ends an `on_exit` that does not end.

**Calls.** Up to 8 calls of kept functions wait in the runner. It gives the VM one at a time, and leaves a slice to the program between two, so that calls that keep coming do not starve it. A program that waits with no room for the call gets a `RuntimeError`. A function that is released before its call has a frame is not called.

**Sleeps** are timers of `Ipc`. The host notes `ticks_us` at the call, and the runner makes its timer after the run, for what is then left. The timer only says when to look: the wait ends when `ticks_us` says that the time has passed, and else the runner makes a timer for the rest. So a sleep never takes less than asked for, also when the timer is due before `ticks_us` has gone as far. A sleep never fails: without a free timer it goes on without one, the runner looks at each slice and asks again, and `slice` says that it ran and not that it waits, so the owner comes back. It cancels the timer when the wait has ended. It takes the marks of its own timers only, with `Timers::take`.

**Handles.** `Platform::close_handle` hears of each handle that the program or a collection closes. Dropping the runner closes none: the owner closes what the process still has open, by its id.

What the next tasks use:

- **Executors and jobs (RS80).** `Runner::slice` is what an executor runs, and `Turn::Waits` lets it sleep until the next deadline of `Ipc` or a result. A slice that says `Ran(Alive)` only because of a sleep without a timer uses almost no fuel, so the executor pauses about 1 ms between such slices. The system is a `Platform`. Jobs of the hardware are cancelled on `Drop`.
- **Loading from the drive (RS32).** `Program::File` names a file that `Platform::files` gives, and the VM reads it in pieces while the process loads. `Turn::Waits` before `Loaded` says that the drive has not answered yet. `Program::Source` and `Program::Image` copy their bytes in `Runner::new`, in one step, so they are for what is short or already in memory. The runner ends a load whose file does not come ("Apps"). A program of a file has the folder of that file as its `sys.path`. A program of a source or an image has an empty one, so its `import` finds only the built-in modules, also for a name that the program has put into `sys.modules`.
- **Modules `zeniba` and `ipc` (RS33).** They reach `ProcessState` through `Host::module_state`. `new_operation` numbers what they wait for, `on_exit` holds the number of that function and `alive` is set by `present` and by taking an event. `Runner::call`, `deliver` and `release` are their way in. A module takes the marks of its own timers with `Timers::take`, by the ids that it keeps, and nothing calls `take_fired` for a Python process, which would take the marks of sleeps. `deliver` answers `false` when nothing waits, and the caller then releases what the result refers to. What was delivered and never fetched belongs to the process in `Ipc`, and goes at `dropped`. A module whose result holds more than that has to decide when it goes earlier.
- **Leases (RS38).** A lease belongs to the process id, `Runner::id`, and ends with `Drop`.

## The module `zeniba`

`badge` is the module and `process` is what it shares with the runner, which `module_state` gives to the wrappers beside the host of the platform. A function only notes what it waits for. `Runner` serves the notes before and after a run: it shows a notice with `Platform::notify`, outside the lock of `Ipc`, and then takes the lock once for the timers and events.

- **Events.** `events(every)` makes an object whose number holds the interval and when the next tick is due, so each keeps its own time and there is no limit to how many there are. The first tick comes at once and sets the rhythm. Ticks that nobody took are skipped, and the next one is the next in the rhythm. A loop left with `break` wakes nobody. `every` is at most 8,388,607 ms, and an object that nobody asks for 24 days may wait up to that long again. A button and a due tick take turns.
- **Nothing is lost.** An event stays in `ProcessState` until the second part of `__next__` has made its value. A wait that ends otherwise, by an exception or a close, leaves it for the next one. A close ends the wait, whose second part then raises `OSError`.
- **One at a time.** With two waits, of the program and of a call above it, only the one on top gets an event, and the VM takes it before anything else runs.

**Where the state of a wait is.** The runner keeps no copy of anything about the object, so there is nothing to bring up to date when another wait reads it.

| State | Holds |
| --- | --- |
| The object's number, in its handle | `every` and when the next tick is due. 0 once it is closed |
| An entry of `waits` | The operation, and the timer |
| That timer | A wake-up, with the due time it was set for. Once fired it is dropped, and its tick is due |

The runner reads the number from the handle that the waiting frame keeps (`Vm::waiting_handle`), so one object is never taken for another.

| What happens | Number | Entry | Timer |
| --- | --- | --- | --- |
| `__next__` starts | | Added | None yet |
| The runner looks at the wait on top and finds nothing | | | One set for another due time is cancelled. One is set if there is none |
| It finds an event and delivers it | | Removed | Cancelled |
| The second part takes the event | A tick: the next due time. A button: unchanged | | |
| `close` | 0 | Removed at the next look, and the second part raises | Cancelled |
| Collection | A handle that a frame keeps is not collected | | |
| The wait ends early, by an exception | | Removed at the next look. The event stays | Cancelled |
| The process is not sliced for a while | The ticks in between are skipped when one is taken | | Fires late |
| Two waits on one object | Both read the one number | One each | One each. The wait below finds its timer stale when it is on top again |
| `Runner::exit` | | All removed | Cancelled |

- **`on_exit`** is a kept function. `Runner::exit` starts it and cancels the ticks first.

## The module `ipc`

`talk` is the module and `peers` is what the runner serves for it: services, requests, topics and subscriptions of `zeniba-core`. Streams, shared buffers and their offers are below.

- **Every call waits for the runner**, also `serve` and `publish`, which `Ipc` answers at once. So all access to `Ipc` is in `Runner::serve`, and the lock is not held while the program runs.
- **Values** go as the codec of `zeniba-core` writes them, 512 bytes at most: `None`, `bool`, `int`, `float`, `str`, `bytes`, `list`, `tuple` (which arrives as a list) and `dict` with `str` keys, 8 deep.
- **Errors** are `ipc.Timeout` (110), `ipc.PeerGone` (104), `ipc.Busy` (16) and `ipc.Missing` (2), which are kinds of `OSError`. A limit of `zeniba-core` is `OSError(105)`, and a name or value that it refuses `ValueError`.
- **Nothing is lost.** A `recv` only looks at a request or a value of a topic and leaves it in `zeniba-core`. `Peers` takes it there at the next look of the runner, once the second part has made the value. A `recv` that raises `MemoryError`, or whose wait ends otherwise, so leaves it as it was, and also what answers a request. A request whose time runs out meanwhile is over, and its `reply` says `False`. Only the wait on top looks. Two things are taken at once and can be lost: a reply, which no other call could get, and the `PeerGone` of a subscription.
- **A request** is refused or sent at once, and its reply is awaited for `timeout_ms`, 2,000 by default. A wait that ends otherwise cancels it. `reply` says `False` for one that has ended. A process keeps the ids of 8 requests that it has not answered: when there are more, one that can no longer be answered goes first, else the oldest.
- **`watch`.** `events(every, watch)` takes up to 8 services, subscriptions and reading streams, which the handle keeps. `READY` is a level: it comes again while something waits. A closed object gives it once. It promises nothing, as a request can end before it is taken, so a loop takes with `timeout_ms=0`, which raises `ipc.Timeout` and does not wait.
- **Time.** What is there when the runner checks the wait is given, also after `timeout_ms`; `ipc.Timeout` comes only when nothing is there. So a `recv` that a callback held up past its time gives what has come meanwhile.
- **`watch` is copied** by `events()`, so a later change of the list does nothing, and `READY` names the object that was looked at.
- **One walk** looks at 1,024 entries of dictionaries at most, deleted ones included, as it is one step, and refuses with `ValueError` what has more. The 1,024 are those of the whole value: every dictionary in it uses them, one that is there twice uses its own twice. Deleted entries keep their places until the dictionary grows, so one with few keys can meet the limit. `dict(d)` or `d.copy()` makes one without the old places.
- **Turns.** Buttons take turns with the rest, where the tick and the watched objects go round, so one busy client hides none of them.
- **Wake-ups.** What a call does for another process goes to `Platform::wake`, and the wake set of `close_all` is the owner's to pass on.

## Streams and offers

`ipc.stream(to, mode, size)` gives `(mine, theirs)`: an end of a stream and an **offer** of the other end. `to` is a service name or a `Call`, of another program. An offer is sent once, in a request or a reply, and only to the process it was made for. A process has 16 end objects at most, and `zeniba-core` gives it 8 ends of live streams.

**Who owns an offer.** Each row has one owner, who frees it once. "Withdraw" frees the whole stream, so `mine` then raises `ipc.PeerGone`.

| The offer is | Owner | What ends it |
| --- | --- | --- |
| Made, not sent | The `Offer` object of the sender | `close`, a collection: withdraw. The sender ends: `close_all` |
| In a value with it twice, sent again, sent to another process, published | The sender still | `ValueError` or `TypeError`, nothing is sent. A call that was answered or dropped already has no process to check against: `reply` withdraws the offer and says `False` |
| In a request that was refused (`Missing`, `Busy`) | The sender still | It may be sent again |
| In a queued request, also one that the server looked at and could not make | The request | Timeout, `PeerGone`, a cancel: withdraw |
| In a reply, not yet taken | The reply | A wait of the client that ends otherwise takes the reply and refuses the offer |
| `reply` said `False` | Nobody | Withdrawn at once |
| In a value that the program has | Its `Stream` object | `close`, a collection, the process ends |
| Refused by the receiver (no room for an end) | Nobody | The sender's end sees `PeerGone`, and `recv` or `request` raises |
| The receiver ends before it took the message | Nobody | `zeniba-core` ends offers to a dead process |

- A spent offer stays as an object, which cannot be sent again.
- **Accepting** is by the runner, when it takes the message from `zeniba-core`, which it does once the program has the value (see **Nothing is lost** above). The handle objects are made closed and get their numbers when the whole value has been built, so a build that runs again after `MemoryError` leaves no second owner behind.
- **A request** with an offer that a `recv` could not make for memory stays queued, offer and all, and the next `recv` gets it whole. **A reply** is taken from `zeniba-core` at once: when its wait ends without the value, what it offers is refused.
- **`read` and `write`** move one piece of at most 512 bytes in a step, so a `read` may give fewer bytes than were written. `read` allocates its `bytes` before it waits and only fills them after, so it cannot fail once the bytes have left the stream. `read(0)` is `ValueError`. A `read` that raises has taken nothing: bytes leave the stream only for the wait on top, in the same look of the runner that delivers the result, and the frame of the second part takes neither `KeyboardInterrupt` nor a call before it has run.
- **A `write` takes turns** as a `read` does: only the wait on top moves bytes, so while a call of a function runs, a waiting `write` waits on. A call that closes the stream so ends the `write` with `OSError` before anything has gone, and a `write` that raises has sent nothing.
- **`READY`** for a reading end: bytes wait, or the writer has ended and this was not told yet. A writing end is `ValueError` in `watch`, also one that has just come.
- **Test:** `peers/tests.rs` is a seeded model of two processes with streams and shared buffers, which make, write, seal, grant, send, take, view, close, time out, reply and end. After each step the ends, the buffer handles and the pool pages of `zeniba-core` are those of the model, and a view reads the bytes of the model.

## Shared buffers

`ipc.buffer(size)` gives a `Buffer` of 1 to 262,144 bytes in the pool, which `write` appends to and `seal` ends. Sealed, its maker reads it with `view()` and offers it with `grant(to)`. `Pipes` keeps the buffers of a process by the numbers of their objects, 16 at most, which is what `zeniba-core` allows.

- **A grant is an offer**, so the table above holds for it, with two differences: withdrawing or refusing it drops only the grant, and the maker's buffer stays. Nobody sees a death.
- **The handle of a grant** in a message has its own kind, so `number_ends` counts ends and buffers apart, and refuses the whole message when either does not fit.
- **A view** reads through `Host::read_shared`, outside a wait. A buffer that has just come may not be accepted yet, so the host commits first. The numbers of objects are never used again, so a view of a closed buffer raises `ValueError` and never shows another one.
- **`write` takes turns** as `Stream.write` does, and one that raises has appended nothing.
- **A buffer stays readable** when its maker ends, and is freed with its last handle.

**Steps.** No call does all of a buffer in one step.

| What | Work |
| --- | --- |
| `buffer(size)` | Takes up to 256 pages of the pool, clears nothing |
| `write` | 512 bytes at most |
| `seal`, `grant`, `size`, `len`, an item, a slice | The same for every size |
| `close`, a collection | Gives back the pages, in a time that is the same for every size |
| The process ends | `close_all` of `zeniba-core`, one step of the system task. It grows with the handles and not with the pages: see below |
| `bytes(view)`, `bytearray(view)`, `extend`, `+=`, a store to a slice | Stepped by the VM. Each read of 512 bytes goes through the lock of `Ipc` |
| Iteration, `sum`, `list` | One item in a step |
| `==`, `str`, `decode`, `write` of a view, `97 in view` | `NotImplementedError`, nothing is read |
| `b'ab' in view` | `False` at once, nothing is read |
| `b'a' + view` | `NotImplementedError`, nothing is read |
| `hash(view)`, `view + b''` | `TypeError` |

**The end of a process.** `Pool::free` links a whole block back at once, so the pages cost nothing by themselves. At most 64 buffer handles end with one process, and for each `close_all` looks through the table of 64 handles twice: some 8,000 looks. At an estimated 10 to 20 cycles a look and 250 MHz this is 0.3 to 0.6 ms for the buffers at the very worst, and a program with a few buffers stays far below 0.1 ms. It is not measured. The lock of `Ipc` is a critical section: meanwhile the core of the system task takes no interrupt, and the other core waits at its next critical section.

## Apps

An app is a folder directly under `rust-apps/` on the drive with a `main.py` or a `main.mpy`, and an optional `app.json`. `app` holds what is pure and of a fixed size, so the launcher (RS61) and the loader can use it without a process.

**Folder names** are 1 to 51 bytes of ASCII letters, digits, `-`, `_` and `.`, with no dot at either end. FAT drops a dot at the end, and hosts hide what starts with one.

**App numbers.** `Apps` gives each folder the `App` of the supervisor, from 1 up, because 0 is the REPL. Names are compared without ASCII case, as FAT does. A number is never freed, so that the failures of an app stay with it while the system runs. The table has 64 places. A badge in development can fill it by renaming folders. Then no new folder starts until a restart, and the reason says so. A list of folders (RS61) must not call `Apps::number`, as that uses up the places.

**`app.json`** is at most 1,024 bytes of UTF-8 and one JSON object. A byte order mark at the start is accepted. Objects and lists go 8 deep, the outer object included.

| Key | Value | Absent |
| --- | --- | --- |
| `name` | 1 to 32 bytes, not only spaces, no control characters and none that change the direction of text | The owner shows the folder name |
| `memory` | The arena of `main.py` in KB: a whole number from 16 to 8192, without sign, leading zero, fraction or exponent. So `1e3` and `2048.0` are refused | 2,048 |
| `background` | A file of the folder, at most 32 bytes: letters, digits and `_` of ASCII, not starting with a digit, and `.py` or `.mpy` in lower case. Not `main.py` or `main.mpy` in any case, which would run one program twice | No second program |
| `needs` | A list of `"ethernet"`, `"ip"` and `"monitor"` | Nothing |

Other keys are skipped, with any value. This differs from V1, which refuses them. A key that is given twice counts the last time, as with Python's `json`, and both values have to be good. A wrong value of a known key refuses the app with a reason for the wearer. A file that is no JSON is refused with its line, wherever the fault is: the file is read to its end before a wrong value counts. Only a file that is nested more than 8 deep is refused at once, so a later mistake in its JSON is not named. Of several wrong values the first is the reason. A `\u` that names half a pair is JSON, so it is skipped under an unknown key, and `name` refuses it. `name` refuses the characters that change the direction of text, those of Unicode's `Bidi_Control`, and those of no width: U+200B to U+200D, U+2060 and U+FEFF.

The background program gets 1,024 KB for now, whatever `memory` says. The supervisor decides whether the memory is free.

### Starting an app

A start has two halves, because the supervisor needs the memory size before there is an arena.

| Step | Who | Ends in |
| --- | --- | --- |
| `Probe` reads `app.json` and looks for `main.py`, then `main.mpy`, then the background file | The owner, before `Supervisor::start` | `Found`, or `Refused` with a reason |
| `Runner::new` with `Program::File(found.entry)`, on an `AppFiles` of the folder | The owner, at `Order::Load` | `Turn::Loaded` or `Turn::Finished` |

Either may wait for the drive. `Found` is a hint: the folder can change before the load. A main file that is gone ends the load as a broken program. One that has been replaced is loaded as it is now, with the memory that the probe said. `Files` refuses a change between two pieces of the same load. To give a start up, drop the probe or the runner. What the drive delivers afterwards finds no one.

**A load always ends.** A probe and a load each wait 5 s for the drive at most, all their waits together, and each wait counts 1 ms at least, so that a drive that puts off every answer cannot hold them. The waits of a large program add up: beside a busy app a read of 512 bytes may take about 6 ms (estimated), so a program of about 400 KB would end with `the drive did not answer` although the drive works. 5 s leave room for a dozen flash changes of 400 ms ahead, and are the time after which an app counts as not responding. The caller gives the time, with each slice, step and delivered answer, and slices or steps again at `load_deadline` or `Probe::deadline`. A wait ends when its answer is delivered, however late the next slice comes. Then the probe says `NoAnswer`, and the runner says `Finished(Err(Broken))` with `OSError: the drive did not answer` as its text. An answer that is delivered at the deadline or later is not taken. While the clock stands still a load cannot end. The watchdog covers that case.

**A process that may not call the volume** has `Remote`. It keeps a call and answers `Later`. Its owner takes the call, carries it to the task that owns the volume, gives the reply to `Remote` and delivers the operation, and the VM makes the same call again. One read carries 512 bytes. A `Remote` is large for its replies, so the image keeps them in a static and lends one to each process: built on the stack it took most of core 1's.

**Each call has a number of its own**, also two that ask for the same thing, and no reply answers a call other than its own. The VM says with `Files::resume` which call it makes again. A call can be given up at any wait: an exception ends the frame, or the process ends. The owner then forgets it when `Runner::expects` no longer says its number. A reply opens nothing, so a forgotten one has nothing to close.

| State | Comes from | Goes to |
| --- | --- | --- |
| Kept | a new call; `keep`, when the task had no room | Sent at `take` |
| Sent | `take` | Replied at `reply` |
| Replied | `reply` | gone when the call is made again with its number |
| gone | `forget`, `clear`, or a new call that finds no free place and takes that of a reply | a late `reply` finds nothing |

A `Remote` keeps three calls: one of the program, one of a call from outside, and one that was given up and not yet forgotten. Numbers go on from one process of a slot to the next.

**Operation numbers** of the drive are the business of whoever owns the drive, and are unique across all processes. Those of `Remote` are the process's own, so there a reply is for the process and the number together. A number is free again only when the hardware has finished with it, or its answer was delivered. So the late answer of a read for a process that is gone has a number that no later process waits for.

**While the app runs**, an `import` waits for the drive as long as it takes. That is no load, and the supervisor takes a wait as a sign of life. Home ends it in the foreground, and Stop or the end of the system elsewhere.

**Paths.** A program sees its own folder as the current directory: `sys.path` is `[""]`, `sys.argv` is `["main.py"]`, and a traceback names `main.py` or `pkg/one.py`. `AppFiles` is the one place that says what a program may read, for `import` and `execfile`. It refuses absolute paths, `..`, `\`, `:`, control characters, text that is not UTF-8 and a part that ends in a dot or a space. `.` and empty parts say nothing. The plan also gives an app `/shared` and `/data`. They come with RS82, which adds them here.

**Case.** FAT compares names without case. `main.py` is found as `MAIN.PY`, and `import Foo` finds `foo.py`. `import Foo, foo` then runs the file twice and gives two modules, where a system with case raises `ImportError` for one of them. No check of a path depends on the case: the rules above look at the shape of a part, and the folder of the app is put in front by the system.

**The drive** is any `Files` that takes paths from its root. `FatDrive` is that for the public volume of `zeniba-store`. It answers at once, and opens the volume for each call, so it is for the task that owns the volume. One call reads at most 1,024 blocks of 512 bytes, which is a folder of 16,000 entries or the chain of a file of several MB, and fails with `EIO` past that. At that size the copies from the flash and the comparison of names are estimated at under 50 ms; no badge has measured it. The task that carries the calls yields after each one, so the other tasks of its executor wait for one call at most. Its mark of a file comes from the first cluster, the size and the time of the folder entry. The driver does not say where a file begins, so the mark reads its first block and no more of the chain. The time has steps of 2 s, and a writer without a clock leaves it the same. So a file rewritten in place at its old size while it loads can go unseen, and what loads is then a mixture of both.

## Owners

Each task that runs processes has one `owner::Owner`: on core 0 one for the foreground process and the REPL, on core 1 one for the two background processes. The supervisor is in a third place. Orders go to the owner that has the process, as `owner::to` says, and `Report`s come back, which `owner::report` gives to the supervisor.

- **One thing at a time.** An owner carries out orders between two slices, never during one. A report can still be on its way when the supervisor gives an order. The supervisor then takes what fits the state of the process and drops the rest. So a failure that crosses an `Exit` is recorded as the stop.
- **Load.** The task makes the arena and the runner itself and hands the runner to `take`. If it cannot, it reports `Finished` with the cause.
- **Turns.** `turn` runs one slice as `zeniba_core::turns` says. A process that waits gets no turn until `wake` or `deliver`. One whose drive does not answer gets one when its load deadline has come.
- **Pause.** A paused process gets no turn. One that writes its traceback or runs `on_exit` does. A pause asked for while a program loads is sent after `Loaded`, so the program may run until it arrives: while `Loaded` waits in its queue, then `Pause` in its own, and to the end of the slice under way. Both queues are read between slices, and that time has to stay within the 100 ms that the plan gives each pause.
- **Exit.** The order carries the time at which the supervisor gives up. An owner that gets it then or later starts no `on_exit`. A process that it was asked to end gets no turn from that time on, whether `on_exit` has started or not, and rests until the `Drop`. The time is looked at when a turn is chosen, so one slice that was already chosen may finish after the 500 ms of `on_exit`.
- **Over.** A process whose owner has said `Exited` gets no turn again, whatever wakes it. Only `Drop` is to come.
- **Drop.** The runner goes with all it holds. Handles, the frame, leases and transfers are given back before the task sends `Dropped` on.
- **Deadlines.** An owner rests until a deadline that its own task sees to. With one of another task, such as the supervisor's, its core would spin until that task has dealt with it.
- **A sleep without a timer.** Its slices only look at the clock. The owner waits 1 ms between two of them, else the core is busy for the whole sleep.
- **Reports of slices.** Only the foreground process sends them, one for each slice. Each carries the time of its slice, so the 5 s of "not responding" are counted between slices, however long a report waits.
- **The lock.** An owner holds no lock on `Ipc`. The runner takes it through `Platform::ipc`, as above, never around output, a file or Python.
- **For the tasks.** A wake-up that comes between `Did::Rest` and the sleep has to stay pending. The other core can set an earlier `Ipc` deadline while this one sleeps. The `WakeSet` of `expire` and `Closed` can name slots of the other owner and has to reach both. A full queue must neither drop nor reorder orders and reports.
- **Jobs.** No library work runs as a job yet, so an owner lends no process. `zeniba_core::jobs` has both sides for when it does.
