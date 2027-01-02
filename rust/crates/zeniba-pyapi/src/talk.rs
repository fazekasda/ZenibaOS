//! The module `ipc`: services with requests and replies, and topics.

use zeniba_py::Value;

use crate::py_module;

#[py_module(name = "ipc")]
pub mod ipc {
    //! Talking to other programs of the badge.

    use core::num::NonZeroU64;

    use zeniba_core::codec::{Item, Reader, Writer};
    use zeniba_core::{
        BUFFER_COPY, BUFFER_PER_PROCESS, Buffers, MESSAGE, STREAM_COPY, STREAM_MAX, STREAM_MIN,
        TIMEOUT_DEFAULT_MS, TIMEOUT_MAX_MS, valid_name,
    };
    use zeniba_py::bind::{Front, Head, NewBytes, Py, Waits};
    use zeniba_py::handle::{Handle, NewHandle, PyClass};
    use zeniba_py::pack::Node;
    use zeniba_py::{Error, Fault, Refused, object};

    use super::Value;
    use crate::peers::{Ask, BAD_OFFER, BAD_PEER, BAD_VALUE, NAME_MAX, Name, OK, To};
    use crate::pipes::{Going, OFFERS, handles};
    use crate::process::ProcessState;

    /// Nothing came in time.
    #[py_const(name = "Timeout")]
    pub const TIMEOUT: Value = object::IPC_TIMEOUT;
    /// The other side has gone.
    #[py_const(name = "PeerGone")]
    pub const PEER_GONE: Value = object::IPC_PEER_GONE;
    /// The name is taken, or too many requests wait.
    #[py_const(name = "Busy")]
    pub const BUSY: Value = object::IPC_BUSY;
    /// Nothing has this name.
    #[py_const(name = "Missing")]
    pub const MISSING: Value = object::IPC_MISSING;

    /// The name under which this program answers.
    #[py_class(kind = 17, name = "Service")]
    pub struct Service;

    /// A request that has to be answered.
    #[py_class(kind = 18, name = "Call")]
    pub struct Call;

    /// A topic that this program follows.
    #[py_class(kind = 19, name = "Subscription")]
    pub struct Subscription;

    /// One end of a stream of bytes, which either reads or writes. After a
    /// writing end is closed, the reader gets what was written and then the
    /// end.
    #[py_class(kind = 20, name = "Stream")]
    pub struct Stream;

    /// The other end of a stream, until it is sent to the program that it was
    /// made for, in a request or a reply.
    #[py_class(kind = 21, name = "Offer")]
    pub struct Offer;

    /// A shared buffer: bytes that one program writes once and that it and
    /// others then read. `with` or `close()` gives it up, after which a view
    /// of it must not be read.
    #[py_class(kind = 22, name = "Buffer")]
    pub struct Shared;

    /// A new shared buffer that takes `size` bytes, 1 to 262144, which
    /// `write` appends and `seal` ends. `OSError(105)` for a program with 16
    /// buffers or 262144 bytes of them, `OSError(12)` without room for the
    /// bytes. A dropped buffer counts until the next collection, so give one
    /// up with `with` or `close()`.
    #[py_fn(finish = buffered)]
    pub fn buffer(mut py: Py, size: u32) -> Result<Waits<(NewHandle<Shared>,)>, Fault> {
        if size == 0 || size as usize > BUFFER_PER_PROCESS {
            return Err(py.raise(Error::Refused(Refused::BufferSize)));
        }
        let handle = py.new_handle::<Shared>()?;
        let mut operation = 0;
        let handle = py.commit_open(handle, (), |state: &mut ProcessState, ()| {
            let number = state.new_object();
            operation = state.ask(Ask::Buffer { number, size });
            Ok(number)
        })?;
        Ok(Waits::new(operation, (handle,)))
    }

    #[py_finish]
    pub fn buffered(
        mut py: Py,
        outcome: Value,
        handle: NewHandle<Shared>,
    ) -> Result<NewHandle<Shared>, Fault> {
        check(&mut py, outcome)?;
        Ok(handle)
    }

    /// The bytes written, the size and whether it is sealed. `ValueError` for
    /// a buffer that is gone.
    fn held(py: &mut Py, this: Handle<Shared>) -> Result<(u32, u32, bool), Fault> {
        match py.ask_as::<ProcessState>()?.peers.buffer(this.number()) {
            Some(held) => Ok(held),
            None => Err(py.raise(Error::StaleShared)),
        }
    }

    /// Appends the start of `data`, no more than 512 bytes, and gives how many
    /// that was: the rest is for the next call. `ValueError` once the buffer
    /// is sealed, or for bytes when it is full.
    #[py_method(Shared, name = "write", finish = filled, returns = "int")]
    pub fn fill(
        mut py: Py,
        this: Handle<Shared>,
        data: Front,
    ) -> Result<Waits<(Handle<Shared>,)>, Fault> {
        let (written, size, sealed) = held(&mut py, this)?;
        let mut chunk = [0; BUFFER_COPY];
        let len = py.front_of(data, &mut chunk)?;
        if sealed || (written == size && len != 0) {
            return Err(py.raise(Error::Refused(Refused::Full)));
        }
        let buffer = this.number();
        let state = py.commit::<ProcessState>()?;
        let slot = state.free_wait();
        if let Some(entry) = state.peers.chunks.get_mut(slot) {
            *entry = (chunk, len);
        }
        let operation = state.ask(Ask::Fill { buffer, slot });
        Ok(Waits::new(operation, (this,)))
    }

    #[py_finish]
    pub fn filled(mut py: Py, outcome: Value, _this: Handle<Shared>) -> Result<Value, Fault> {
        count(&mut py, outcome)?;
        Ok(outcome)
    }

    /// Ends the writing: from now on the buffer can be read and granted.
    /// `ValueError` for a sealed one.
    #[py_method(Shared, name = "seal", finish = sealed)]
    pub fn seal(mut py: Py, this: Handle<Shared>) -> Result<Waits<(Handle<Shared>,)>, Fault> {
        if held(&mut py, this)?.2 {
            return Err(py.raise(Error::Refused(Refused::Full)));
        }
        let buffer = this.number();
        let state = py.commit::<ProcessState>()?;
        let operation = state.ask(Ask::Seal { buffer });
        Ok(Waits::new(operation, (this,)))
    }

    #[py_finish]
    pub fn sealed(mut py: Py, outcome: Value, _this: Handle<Shared>) -> Result<(), Fault> {
        check(&mut py, outcome)
    }

    /// What `grant` keeps while it waits.
    type Granting = (Handle<Shared>, NewHandle<Offer>);

    /// An offer of this buffer to `to`, a service name or a `Call`. It goes
    /// as the offer of a stream does. `ValueError` before the buffer is
    /// sealed and for a grant to this program itself, `OSError(105)` for a
    /// program with 16 buffers and grants, or with 8 offers that it has not
    /// sent, of streams and buffers together.
    #[py_method(Shared, name = "grant", finish = granted, returns = "Offer")]
    pub fn grant(mut py: Py, this: Handle<Shared>, to: Value) -> Result<Waits<Granting>, Fault> {
        if !held(&mut py, this)?.2 {
            return Err(py.raise(Error::Refused(Refused::Unsealed)));
        }
        let to = target(&mut py, to)?;
        let offer = py.new_handle::<Offer>()?;
        let buffer = this.number();
        let mut operation = 0;
        let offer = py.commit_open(offer, (), |state: &mut ProcessState, ()| {
            let number = state.new_object();
            operation = state.ask(Ask::Grant { buffer, to, number });
            Ok(number)
        })?;
        Ok(Waits::new(operation, (this, offer)))
    }

    #[py_finish]
    pub fn granted(
        mut py: Py,
        outcome: Value,
        _this: Handle<Shared>,
        offer: NewHandle<Offer>,
    ) -> Result<NewHandle<Offer>, Fault> {
        check(&mut py, outcome)?;
        Ok(offer)
    }

    /// The bytes of a sealed buffer, read where they lie: `len`, items,
    /// slices, iteration, `bytes()`, `bytearray()` and `memoryview()` of it
    /// work. For the rest, such as `==`, `decode` or `write`, copy it with
    /// `bytes()` first. It must not be read once the buffer is closed.
    #[py_method(Shared, name = "view", returns = "memoryview")]
    pub fn view(mut py: Py, this: Handle<Shared>) -> Result<Value, Fault> {
        let (len, _, sealed) = held(&mut py, this)?;
        if !sealed {
            return Err(py.raise(Error::Refused(Refused::Unsealed)));
        }
        py.shared_view(&this, len as usize)
    }

    /// The bytes that have been written.
    #[py_getter(Shared, name = "size")]
    pub fn size(mut py: Py, this: Handle<Shared>) -> Result<Value, Fault> {
        let (len, ..) = held(&mut py, this)?;
        py.value(len)
    }

    /// What `stream` keeps while it waits.
    type Pair = (NewHandle<Stream>, NewHandle<Offer>);

    /// A new stream to `to`, a service name or a `Call`: `(mine, theirs)`.
    /// `mode` is what `mine` does, `"r"` or `"w"`. `size` is 4096 to 65536
    /// bytes. `theirs` is an offer of the other end: it goes once, in the
    /// request or the reply to `to` and to no other program, and `ValueError`
    /// otherwise; it cannot be published. A `request` that raises
    /// `ipc.Missing` or `ipc.Busy` has not sent it. A `recv` or `request` that
    /// cannot take it for the limit of ends raises `OSError(105)`, and the
    /// request or reply is lost.
    /// `ValueError` for a stream to this program itself. `OSError(105)` for a
    /// program with 8 streams, `OSError(12)` without room for the bytes.
    #[py_fn(keywords, finish = streaming, returns = "tuple[Stream, Offer]")]
    pub fn stream(
        mut py: Py,
        to: Value,
        #[py(default = None)] mode: Option<Head>,
        #[py(default = 4096)] size: u32,
    ) -> Result<Waits<Pair>, Fault> {
        let writer = match mode {
            None => false,
            Some(mode) => match py.short_str(mode, 1)? {
                Some("r") => false,
                Some("w") => true,
                _ => return Err(py.raise(Error::Refused(Refused::Mode))),
            },
        };
        if !(STREAM_MIN..=STREAM_MAX).contains(&(size as usize)) {
            return Err(py.raise(Error::Refused(Refused::Size)));
        }
        let to = target(&mut py, to)?;
        let mine = py.new_handle::<Stream>()?;
        let offer = py.new_handle::<Offer>()?;
        let mut operation = 0;
        let pair = py.commit_open_two(mine, offer, |state: &mut ProcessState| {
            let numbers = (state.new_object(), state.new_object());
            operation = state.ask(Ask::Stream {
                to,
                writer,
                capacity: size,
                numbers,
            });
            Ok(numbers)
        })?;
        Ok(Waits::new(operation, pair))
    }

    #[py_finish]
    pub fn streaming(
        mut py: Py,
        outcome: Value,
        mine: NewHandle<Stream>,
        offer: NewHandle<Offer>,
    ) -> Result<Value, Fault> {
        check(&mut py, outcome)?;
        py.value((mine, offer))
    }

    /// Whom a stream or a grant is for.
    fn target(py: &mut Py, to: Value) -> Result<To, Fault> {
        match py.handle_parts(to)? {
            Some((kind, number)) if kind == <Call as PyClass>::KIND => match number {
                Some(number) => Ok(To::Call(number)),
                None => Err(py.raise(Error::Raised(object::OS_ERROR))),
            },
            _ => match py.as_head(to)? {
                Some(name) => Ok(To::Service(name_of(py, name)?)),
                None => Err(py.raise(Error::WrongArgumentType)),
            },
        }
    }

    /// What `Stream.read` keeps while it waits.
    type Reading = (Handle<Stream>, NewBytes);

    /// The next bytes of the stream: at least one, and no more than `n` or
    /// than 512, which may be fewer than have been written, as from a socket.
    /// `b""` at the end, and `ValueError` for an `n` of 0, which would look
    /// like it. `ipc.PeerGone` if the writer died. Without
    /// `timeout_ms` it waits for bytes, and with 0 it takes only what is
    /// there: `ipc.Timeout`.
    #[py_method(Stream, name = "read", keywords, finish = read_bytes, returns = "bytes")]
    pub fn read(
        mut py: Py,
        this: Handle<Stream>,
        #[py(default = 4096)] n: u32,
        #[py(default = None)] timeout_ms: Option<u32>,
    ) -> Result<Waits<Reading>, Fault> {
        direction(&mut py, this, false)?;
        if n == 0 {
            return Err(py.raise(Error::Refused(Refused::Count)));
        }
        let len = usize::try_from(n).map_or(STREAM_COPY, |n| n.min(STREAM_COPY));
        let bytes = py.zeroed_bytes(len)?;
        let stream = this.number();
        let state = py.commit::<ProcessState>()?;
        let operation = state.ask(Ask::Read {
            stream,
            len,
            timeout_ms,
            deadline: None,
        });
        Ok(Waits::new(operation, (this, bytes)))
    }

    #[py_finish]
    pub fn read_bytes(
        mut py: Py,
        outcome: Value,
        _this: Handle<Stream>,
        bytes: NewBytes,
    ) -> Result<Value, Fault> {
        let count = count(&mut py, outcome)?;
        let mut piece = [0; STREAM_COPY];
        let from = py.ask_as::<ProcessState>()?.peers.piece().get(..count);
        let to = piece.get_mut(..count).ok_or(Fault::Corrupt)?;
        to.copy_from_slice(from.unwrap_or_default());
        let value = py.fill(&bytes, to)?;
        if count > 0 {
            py.commit::<ProcessState>()?.peers.took_piece(count);
        }
        Ok(value)
    }

    /// Writes the start of `data`, no more than 512 bytes, and gives how many
    /// that was: the rest is for the next call. It waits while the stream is
    /// full, and while a call of a function runs. `ipc.PeerGone` if the reader
    /// has gone, `OSError` if the stream is closed meanwhile. A `write` that
    /// raises has sent nothing.
    #[py_method(Stream, name = "write", keywords, finish = written, returns = "int")]
    pub fn write(
        mut py: Py,
        this: Handle<Stream>,
        data: Front,
        #[py(default = None)] timeout_ms: Option<u32>,
    ) -> Result<Waits<(Handle<Stream>,)>, Fault> {
        direction(&mut py, this, true)?;
        let mut chunk = [0; STREAM_COPY];
        let len = py.front_of(data, &mut chunk)?;
        let stream = this.number();
        let state = py.commit::<ProcessState>()?;
        let slot = state.free_wait();
        if let Some(entry) = state.peers.chunks.get_mut(slot) {
            *entry = (chunk, len);
        }
        let operation = state.ask(Ask::Write {
            stream,
            slot,
            timeout_ms,
            deadline: None,
        });
        Ok(Waits::new(operation, (this,)))
    }

    #[py_finish]
    pub fn written(mut py: Py, outcome: Value, _this: Handle<Stream>) -> Result<Value, Fault> {
        count(&mut py, outcome)?;
        Ok(outcome)
    }

    /// `ValueError` for the end that does the other thing.
    fn direction(py: &mut Py, this: Handle<Stream>, writes: bool) -> Result<(), Fault> {
        match py.ask_as::<ProcessState>()?.peers.writes(this.number()) {
            Some(writer) if writer != writes => Err(py.raise(Error::Refused(Refused::End))),
            _ => Ok(()),
        }
    }

    /// The number of bytes of the outcome of `read` and `write`.
    fn count(py: &mut Py, outcome: Value) -> Result<usize, Fault> {
        let number = outcome.as_int().ok_or(Fault::Corrupt)?;
        match usize::try_from(number) {
            Ok(count) => Ok(count),
            Err(_) => Err(py.raise(Error::Ipc(number.unsigned_abs()))),
        }
    }

    /// Answers under `name` from now on. `ipc.Busy` if another program does,
    /// `ValueError` for a bad name or a second one.
    #[py_fn(finish = served)]
    pub fn serve(mut py: Py, name: Head) -> Result<Waits<(NewHandle<Service>,)>, Fault> {
        let name = name_of(&mut py, name)?;
        let handle = py.new_handle::<Service>()?;
        let mut operation = 0;
        let handle = py.commit_open(handle, (), |state: &mut ProcessState, ()| {
            let number = state.new_object();
            operation = state.ask(Ask::Serve { number, name });
            Ok(number)
        })?;
        Ok(Waits::new(operation, (handle,)))
    }

    #[py_finish]
    pub fn served(
        mut py: Py,
        outcome: Value,
        handle: NewHandle<Service>,
    ) -> Result<NewHandle<Service>, Fault> {
        check(&mut py, outcome)?;
        Ok(handle)
    }

    /// Follows the topic `name`, which need not exist yet.
    #[py_fn(finish = subscribed)]
    pub fn subscribe(mut py: Py, name: Head) -> Result<Waits<(NewHandle<Subscription>,)>, Fault> {
        let name = name_of(&mut py, name)?;
        let handle = py.new_handle::<Subscription>()?;
        let mut operation = 0;
        let handle = py.commit_open(handle, (), |state: &mut ProcessState, ()| {
            let number = state.new_object();
            operation = state.ask(Ask::Subscribe { number, name });
            Ok(number)
        })?;
        Ok(Waits::new(operation, (handle,)))
    }

    #[py_finish]
    pub fn subscribed(
        mut py: Py,
        outcome: Value,
        handle: NewHandle<Subscription>,
    ) -> Result<NewHandle<Subscription>, Fault> {
        check(&mut py, outcome)?;
        Ok(handle)
    }

    /// Sets the value of the topic `name`, of which this program is then the
    /// one publisher. `ipc.Busy` if another program is. A dictionary that lost
    /// many keys may be too long to send: send a copy, `dict(d)` or `d.copy()`.
    #[py_fn(finish = done)]
    pub fn publish(mut py: Py, name: Head, value: Value) -> Result<Waits<()>, Fault> {
        let name = name_of(&mut py, name)?;
        let state = send(py, value, false)?;
        let operation = state.ask(Ask::Publish { name });
        Ok(Waits::new(operation, ()))
    }

    /// Gives the topic up. `ipc.Missing` if this program does not publish it.
    #[py_fn(finish = done)]
    pub fn unpublish(mut py: Py, name: Head) -> Result<Waits<()>, Fault> {
        let name = name_of(&mut py, name)?;
        let state = py.commit::<ProcessState>()?;
        let operation = state.ask(Ask::Unpublish { name });
        Ok(Waits::new(operation, ()))
    }

    #[py_finish]
    pub fn done(mut py: Py, outcome: Value) -> Result<(), Fault> {
        check(&mut py, outcome)
    }

    /// Sends `value` to the service `name` and waits for its reply, which it
    /// gives. `ipc.Missing`, `ipc.Busy`, `ipc.Timeout` or `ipc.PeerGone`. A
    /// server without room for a stream end of `value` raises `OSError(105)`
    /// in its `recv`, and this call waits until its time is over.
    /// A dictionary that lost many keys may be too long to send: send a copy,
    /// `dict(d)` or `d.copy()`.
    #[py_fn(keywords, finish = replied)]
    pub fn request(
        mut py: Py,
        name: Head,
        value: Value,
        #[py(default = None)] timeout_ms: Option<u32>,
    ) -> Result<Waits<()>, Fault> {
        let name = name_of(&mut py, name)?;
        let timeout_ms = timeout_ms.unwrap_or(TIMEOUT_DEFAULT_MS as u32);
        if timeout_ms == 0 || u64::from(timeout_ms) > TIMEOUT_MAX_MS {
            return Err(py.raise(Error::Refused(Refused::Timeout)));
        }
        let state = send(py, value, true)?;
        let operation = state.ask(Ask::Request {
            name,
            timeout_ms,
            sent: None,
        });
        Ok(Waits::new(operation, ()))
    }

    #[py_finish]
    pub fn replied(mut py: Py, outcome: Value) -> Result<Value, Fault> {
        check(&mut py, outcome)?;
        let (value, ends) = received(&mut py)?;
        open(&mut py, &ends)?;
        py.commit::<ProcessState>()?.peers.taken();
        Ok(value)
    }

    /// What `Service.recv` keeps while it waits.
    type Taking = (Handle<Service>, NewHandle<Call>);

    /// The next request and what answers it. Without `timeout_ms` it waits
    /// for one, and with 0 it takes only what is there. What is there when the
    /// runner checks the wait is given, also after `timeout_ms`;
    /// `ipc.Timeout` comes only when nothing is there.
    #[py_method(Service, name = "recv", keywords, finish = requested,
                returns = "tuple[object, Call]")]
    pub fn recv(
        mut py: Py,
        this: Handle<Service>,
        #[py(default = None)] timeout_ms: Option<u32>,
    ) -> Result<Waits<Taking>, Fault> {
        let call = py.new_handle::<Call>()?;
        let service = this.number();
        let mut operation = 0;
        let call = py.commit_open(call, (), |state: &mut ProcessState, ()| {
            let number = state.new_object();
            operation = state.ask(Ask::Recv {
                service,
                call: number,
                timeout_ms,
                deadline: None,
            });
            Ok(number)
        })?;
        Ok(Waits::new(operation, (this, call)))
    }

    #[py_finish]
    pub fn requested(
        mut py: Py,
        outcome: Value,
        _this: Handle<Service>,
        call: NewHandle<Call>,
    ) -> Result<Value, Fault> {
        check(&mut py, outcome)?;
        let (value, ends) = received(&mut py)?;
        let pair = py.value((value, call))?;
        open(&mut py, &ends)?;
        py.commit::<ProcessState>()?.peers.taken();
        Ok(pair)
    }

    /// Answers the request with `value`. `False` if it has ended: its time is
    /// over, the client has gone or it was answered before, and an offer in
    /// `value` is then withdrawn. A dictionary that lost many keys may be too
    /// long to send: send a copy, `dict(d)` or `d.copy()`.
    #[py_method(Call, name = "reply", finish = answered, returns = "bool")]
    pub fn reply(
        py: Py,
        this: Handle<Call>,
        value: Value,
    ) -> Result<Waits<(Handle<Call>,)>, Fault> {
        let call = this.number();
        let state = send(py, value, true)?;
        let operation = state.ask(Ask::Reply { call });
        Ok(Waits::new(operation, (this,)))
    }

    #[py_finish]
    pub fn answered(mut py: Py, outcome: Value, _this: Handle<Call>) -> Result<Value, Fault> {
        // A number says why nothing was sent.
        if outcome.as_int().is_some() {
            check(&mut py, outcome)?;
        }
        Ok(outcome)
    }

    /// The newest value of the topic that this subscription has not had.
    /// `ipc.PeerGone` once when its publisher goes, after which it waits for
    /// the next. Without `timeout_ms` it waits, and with 0 it takes only what
    /// is there. What is there when the runner checks the wait is given, also
    /// after `timeout_ms`; `ipc.Timeout` comes only when nothing is there. A
    /// `MemoryError` can take the place of a `PeerGone`, which is then not
    /// told again.
    #[py_method(Subscription, name = "recv", keywords, finish = newer)]
    pub fn news(
        py: Py,
        this: Handle<Subscription>,
        #[py(default = None)] timeout_ms: Option<u32>,
    ) -> Result<Waits<(Handle<Subscription>,)>, Fault> {
        let state = py.commit::<ProcessState>()?;
        let operation = state.ask(Ask::News {
            subscription: this.number(),
            timeout_ms,
            deadline: None,
        });
        Ok(Waits::new(operation, (this,)))
    }

    #[py_finish]
    pub fn newer(mut py: Py, outcome: Value, _this: Handle<Subscription>) -> Result<Value, Fault> {
        check(&mut py, outcome)?;
        let (value, ends) = received(&mut py)?;
        open(&mut py, &ends)?;
        py.commit::<ProcessState>()?.peers.taken();
        Ok(value)
    }

    fn name_of(py: &mut Py, name: Head) -> Result<Name, Fault> {
        let text = py.short_str(name, NAME_MAX)?;
        match text.filter(|text| valid_name(text)).map(Name::new) {
            Some(name) => Ok(name),
            None => Err(py.raise(Error::Refused(Refused::Name))),
        }
    }

    /// Encodes `value` for the call that is noted next. `offers` says whether
    /// offers may be in it.
    fn send<'p>(
        mut py: Py<'p, '_, '_>,
        value: Value,
        offers: bool,
    ) -> Result<&'p mut ProcessState, Fault> {
        let mut known = [None; OFFERS];
        let pipes = &py.ask_as::<ProcessState>()?.peers.pipes;
        for (to, offer) in known.iter_mut().zip(pipes.offers()) {
            *to = Some((offer.number, offer.handle));
        }
        let mut going: Going = [None; OFFERS];
        let mut wrong = None;
        let mut bytes = [0; MESSAGE];
        let mut writer = Writer::new(&mut bytes);
        py.walk(value, MESSAGE, &mut |node| {
            let Node::Handle { kind, number } = node else {
                return item(node).is_some_and(|item| writer.put(item).is_ok());
            };
            if !offers || kind != <Offer as PyClass>::KIND {
                wrong = Some(Error::WrongArgumentType);
                return false;
            }
            // Closed, spent or twice in the value.
            let found = known.iter().flatten().find(|(of, _)| Some(*of) == number);
            let found = found.filter(|(number, _)| !going.contains(&Some(*number)));
            let free = going.iter_mut().find(|entry| entry.is_none());
            match (found, free) {
                (Some(&(number, handle)), Some(free)) => {
                    *free = Some(number);
                    writer.put(Item::Handle(handle)).is_ok()
                }
                _ => {
                    wrong = Some(Error::Refused(Refused::Offer));
                    false
                }
            }
        })
        .map_err(|fault| wrong.map_or(fault, |error| py.raise(error)))?;
        let Ok(length) = writer.finish() else {
            return Err(py.raise(Error::Refused(Refused::Value)));
        };
        let state = py.commit::<ProcessState>()?;
        state.peers.outbox = bytes;
        state.peers.outbox_len = length;
        state.peers.going = going;
        Ok(state)
    }

    /// The object of an offer that came.
    enum Taken {
        Stream(NewHandle<Stream>),
        Buffer(NewHandle<Shared>),
    }

    /// The objects of the offers in a value, closed until the value is whole,
    /// with their numbers.
    type Ends = [Option<(Taken, NonZeroU64)>; OFFERS];

    /// The value that came, made anew.
    fn received(py: &mut Py) -> Result<(Value, Ends), Fault> {
        let mut bytes = [0; MESSAGE];
        let peers = &py.ask_as::<ProcessState>()?.peers;
        let held = peers.held();
        let inbox = peers.inbox();
        let length = inbox.len();
        let to = bytes.get_mut(..length).ok_or(Fault::Corrupt)?;
        to.copy_from_slice(inbox);
        let mut ends: Ends = [const { None }; OFFERS];
        let mut grants = [false; OFFERS];
        let message = bytes.get(..length).ok_or(Fault::Corrupt)?;
        for (grant, handle) in grants.iter_mut().zip(handles(message)) {
            *grant = Buffers::is_grant(&handle);
        }
        for ((end, number), grant) in ends.iter_mut().zip(held).zip(grants) {
            if let Some(number) = number {
                let taken = match grant {
                    true => Taken::Buffer(py.new_handle::<Shared>()?),
                    false => Taken::Stream(py.new_handle::<Stream>()?),
                };
                *end = Some((taken, number));
            }
        }
        let mut made = ends.iter().flatten();
        let mut reader = Reader::new(bytes.get(..length).ok_or(Fault::Corrupt)?);
        let value = py.build(&mut || match reader.read().ok().flatten()? {
            Item::Handle(_) => made.next().map(|(end, _)| {
                Node::Made(match end {
                    Taken::Stream(end) => end.made(),
                    Taken::Buffer(buffer) => buffer.made(),
                })
            }),
            item => node(item),
        })?;
        Ok((value, ends))
    }

    /// Opens the objects, after which nothing of the value can fail.
    fn open(py: &mut Py, ends: &Ends) -> Result<(), Fault> {
        for (end, number) in ends.iter().flatten() {
            match end {
                Taken::Stream(end) => py.open_new(end, *number)?,
                Taken::Buffer(buffer) => py.open_new(buffer, *number)?,
            }
        }
        Ok(())
    }

    fn check(py: &mut Py, outcome: Value) -> Result<(), Fault> {
        match outcome.as_int().ok_or(Fault::Corrupt)? {
            OK => Ok(()),
            // Names and values are checked before, so one thing is left.
            BAD_VALUE => Err(py.raise(Error::Refused(Refused::SecondService))),
            BAD_OFFER => Err(py.raise(Error::Refused(Refused::Offer))),
            BAD_PEER => Err(py.raise(Error::Refused(Refused::Itself))),
            number => {
                let number = u32::try_from(number).map_err(|_| Fault::Corrupt)?;
                Err(py.raise(Error::Ipc(number)))
            }
        }
    }

    /// `None` for a handle.
    fn item(node: Node<'_>) -> Option<Item<'_>> {
        Some(match node {
            Node::None => Item::None,
            Node::Bool(value) => Item::Bool(value),
            Node::Int(value) => Item::Int(value),
            Node::Float(value) => Item::Float(value),
            Node::Str(text) => Item::Str(text),
            Node::Bytes(bytes) => Item::Bytes(bytes),
            Node::List(count) => Item::List(count),
            Node::Dict(count) => Item::Dict(count),
            Node::Key(key) => Item::Key(key),
            Node::End => Item::End,
            Node::Handle { .. } | Node::Made(_) => return None,
        })
    }

    /// `None` for a handle.
    fn node(item: Item<'_>) -> Option<Node<'_>> {
        Some(match item {
            Item::None => Node::None,
            Item::Bool(value) => Node::Bool(value),
            Item::Int(value) => Node::Int(value),
            Item::Float(value) => Node::Float(value),
            Item::Str(text) => Node::Str(text),
            Item::Bytes(bytes) => Node::Bytes(bytes),
            Item::List(count) => Node::List(count),
            Item::Dict(count) => Node::Dict(count),
            Item::Key(key) => Node::Key(key),
            Item::End => Node::End,
            Item::Handle(_) => return None,
        })
    }
}
