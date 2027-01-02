//! The module `ipc`: services with requests and replies, and topics.

use zeniba_py::Value;

use crate::py_module;

#[py_module(name = "ipc")]
pub mod ipc {
    //! Talking to other programs of the badge.

    use zeniba_core::codec::{Item, Reader, Writer};
    use zeniba_core::{MESSAGE, TIMEOUT_DEFAULT_MS, TIMEOUT_MAX_MS, valid_name};
    use zeniba_py::bind::{Head, Py, Waits};
    use zeniba_py::handle::{Handle, NewHandle};
    use zeniba_py::pack::Node;
    use zeniba_py::{Error, Fault, Refused, object};

    use super::Value;
    use crate::peers::{Ask, BAD_VALUE, NAME_MAX, Name, OK};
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
        let state = send(py, value)?;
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
    /// gives. `ipc.Missing`, `ipc.Busy`, `ipc.Timeout` or `ipc.PeerGone`.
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
        let state = send(py, value)?;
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
        let value = received(&mut py)?;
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
        let value = received(&mut py)?;
        let pair = py.value((value, call))?;
        py.commit::<ProcessState>()?.peers.taken();
        Ok(pair)
    }

    /// Answers the request with `value`. `False` if it has ended: its time is
    /// over, the client has gone or it was answered before. A dictionary that
    /// lost many keys may be too long to send: send a copy, `dict(d)` or
    /// `d.copy()`.
    #[py_method(Call, name = "reply", finish = answered, returns = "bool")]
    pub fn reply(
        py: Py,
        this: Handle<Call>,
        value: Value,
    ) -> Result<Waits<(Handle<Call>,)>, Fault> {
        let call = this.number();
        let state = send(py, value)?;
        let operation = state.ask(Ask::Reply { call });
        Ok(Waits::new(operation, (this,)))
    }

    #[py_finish]
    pub fn answered(_py: Py, outcome: Value, _this: Handle<Call>) -> Value {
        outcome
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
        let value = received(&mut py)?;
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

    /// Encodes `value` for the call that is noted next.
    fn send<'p>(mut py: Py<'p, '_, '_>, value: Value) -> Result<&'p mut ProcessState, Fault> {
        let mut bytes = [0; MESSAGE];
        let mut writer = Writer::new(&mut bytes);
        py.walk(value, MESSAGE, &mut |node| writer.put(item(node)).is_ok())?;
        let Ok(length) = writer.finish() else {
            return Err(py.raise(Error::Refused(Refused::Value)));
        };
        let state = py.commit::<ProcessState>()?;
        state.peers.outbox = bytes;
        state.peers.outbox_len = length;
        Ok(state)
    }

    /// The value that came, made anew.
    fn received(py: &mut Py) -> Result<Value, Fault> {
        let mut bytes = [0; MESSAGE];
        let inbox = py.ask_as::<ProcessState>()?.peers.inbox();
        let length = inbox.len();
        let to = bytes.get_mut(..length).ok_or(Fault::Corrupt)?;
        to.copy_from_slice(inbox);
        let mut reader = Reader::new(bytes.get(..length).ok_or(Fault::Corrupt)?);
        py.build(&mut || reader.read().ok().flatten().and_then(node))
    }

    fn check(py: &mut Py, outcome: Value) -> Result<(), Fault> {
        match outcome.as_int().ok_or(Fault::Corrupt)? {
            OK => Ok(()),
            // Names and values are checked before, so one thing is left.
            BAD_VALUE => Err(py.raise(Error::Refused(Refused::SecondService))),
            number => {
                let number = u32::try_from(number).map_err(|_| Fault::Corrupt)?;
                Err(py.raise(Error::Ipc(number)))
            }
        }
    }

    fn item(node: Node<'_>) -> Item<'_> {
        match node {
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
        }
    }

    /// `None` for a handle, which cannot be sent yet.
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
