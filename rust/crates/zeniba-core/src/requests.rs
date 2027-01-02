//! Named services with request and reply, with the rules of V1's `zeniba_ipc`.
//!
//! A server registers one name. A client sends bytes to the name, or to a
//! [`Token`] that names one registration. The server takes requests oldest
//! first and replies. A request lies in the table of its client, so no process
//! can take a record that another is entitled to, and its ending waits there
//! until the client takes it. The table never reads the bytes.
//!
//! The bytes lie in memory that the owner lends, which may be PSRAM.
//!
//! The statuses of V1 are `Ok` and [`Error::Missing`], [`Error::Busy`],
//! [`Error::Limit`], [`Error::Timeout`] and [`Error::PeerGone`].

use crate::id::{PROCESSES, PerProcess, ProcessId, WakeSet};
use crate::name::Name;
use crate::table::{Key, Table};
use crate::{Error, Time};

/// Bytes in one request or reply.
pub const MESSAGE: usize = 512;
/// Requests that one client has, ended ones that it has not taken included.
pub const OPEN_REQUESTS: usize = 4;
/// Requests that wait for one service to take them.
pub const QUEUE_DEPTH: usize = 4;
/// The time limit of a request whose caller names none.
pub const TIMEOUT_DEFAULT_MS: u64 = 2_000;
/// The longest time limit.
pub const TIMEOUT_MAX_MS: u64 = 60_000;

/// Request records of all processes.
const RECORDS: usize = PROCESSES * OPEN_REQUESTS;

/// Where [`Requests`] keeps the bytes of the requests and replies: 8 KB. It
/// may hold anything at the start.
pub type RequestValues = [[u8; MESSAGE]; RECORDS];

/// Names one registration. It does not name the next one of the same name.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Token {
    server: ProcessId,
    key: Key,
}

impl Token {
    /// The process that registered, to whom a stream can be offered.
    pub const fn server(self) -> ProcessId {
        self.server
    }
}

/// Where a request goes.
#[derive(Clone, Copy, Debug)]
pub enum Target<'a> {
    /// Whoever holds the name now.
    Name(&'a str),
    /// One registration.
    Token(Token),
}

/// Names one request of one client.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RequestId {
    client: ProcessId,
    key: Key,
}

impl RequestId {
    pub const fn client(self) -> ProcessId {
        self.client
    }
}

#[derive(Clone, Copy)]
struct Service {
    owner: ProcessId,
    name: Name,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum State {
    /// The server has not taken it.
    Queued,
    /// The server has it and owes a reply.
    Serving,
    /// Waits for the client. For `Ok` the bytes are the reply.
    Ended(Result<(), Error>),
}

struct Request {
    client: ProcessId,
    server: ProcessId,
    state: State,
    deadline: Time,
    /// The place in the service's queue.
    order: u64,
    /// Of the request, or of the reply once there is one.
    length: usize,
}

impl Request {
    /// Not ended yet.
    fn pending(&self) -> bool {
        !matches!(self.state, State::Ended(_))
    }
}

struct Process {
    service: Table<Service, 1>,
    sent: Table<Request, OPEN_REQUESTS>,
}

/// The services and requests of all processes. Every method looks at no more
/// than `PROCESSES * OPEN_REQUESTS` requests and copies no more than
/// [`MESSAGE`] bytes.
pub struct Requests<'m> {
    processes: PerProcess<Process>,
    /// Requests accepted so far.
    accepted: u64,
    /// The bytes of record `i` of the client in slot `s` are at
    /// `s * OPEN_REQUESTS + i`.
    values: &'m mut [[u8; MESSAGE]],
}

impl<'m> Requests<'m> {
    pub const fn new(values: &'m mut RequestValues) -> Self {
        let mut this = Self::empty();
        this.values = values;
        this
    }

    /// Without memory for values, see [`crate::Ipc::empty`].
    pub(crate) const fn empty() -> Self {
        Self {
            processes: PerProcess::new(),
            accepted: 0,
            values: &mut [],
        }
    }

    pub(crate) fn lend(&mut self, values: &'m mut RequestValues) {
        self.values = values;
    }

    /// `Busy` while the slot still holds a process that was not closed.
    pub(crate) fn start(&mut self, process: ProcessId) -> Result<(), Error> {
        let empty = Process {
            service: Table::new(),
            sent: Table::new(),
        };
        self.processes.start(process, empty)
    }

    /// Drops the registration and the requests of the process. What it had not
    /// answered ends with `PeerGone`. A request holds only bytes, so nothing
    /// comes back.
    pub(crate) fn close_all(&mut self, process: ProcessId) -> Result<WakeSet, Error> {
        self.processes.close(process)?;
        Ok(self.fail_requests(process))
    }

    /// Takes the name for the process. `Invalid` for a bad name or a second
    /// name, `Busy` while another registration holds it.
    pub fn register(&mut self, process: ProcessId, name: &str) -> Result<Token, Error> {
        let name = Name::parse(name).ok_or(Error::Invalid)?;
        if self.processes.get(process)?.service.iter().next().is_some() {
            return Err(Error::Invalid);
        }
        if self.find(name).is_some() {
            return Err(Error::Busy);
        }
        let service = Service {
            owner: process,
            name,
        };
        let table = &mut self.processes.get_mut(process)?.service;
        let key = table.insert(service).ok_or(Error::Invalid)?;
        Ok(Token {
            server: process,
            key,
        })
    }

    /// Gives the name up. Requests that the process has not answered end with
    /// `PeerGone`. `Missing` if it had no name.
    pub fn unregister(&mut self, process: ProcessId) -> Result<WakeSet, Error> {
        let table = &mut self.processes.get_mut(process)?.service;
        let key = table.iter().next().map(|(key, _)| key);
        key.and_then(|key| table.remove(key))
            .ok_or(Error::Missing)?;
        Ok(self.fail_requests(process))
    }

    /// The present registration of the name.
    pub fn lookup(&self, name: &str) -> Option<Token> {
        self.find(Name::parse(name)?)
    }

    /// Queues a request and wakes the server. It copies the bytes.
    ///
    /// `Invalid` for more than [`MESSAGE`] bytes or a time limit outside 1 to
    /// [`TIMEOUT_MAX_MS`], `Missing` if nothing serves the target, `Limit` if
    /// the client has [`OPEN_REQUESTS`], `Busy` if [`QUEUE_DEPTH`] requests
    /// wait for the service. A refused request holds nothing.
    pub fn request(
        &mut self,
        client: ProcessId,
        target: Target<'_>,
        bytes: &[u8],
        now: Time,
        timeout_ms: u64,
    ) -> Result<(RequestId, WakeSet), Error> {
        if bytes.len() > MESSAGE || !(1..=TIMEOUT_MAX_MS).contains(&timeout_ms) {
            return Err(Error::Invalid);
        }
        let held = self.processes.get(client)?.sent.iter().count();
        let token = match target {
            Target::Name(name) => self.lookup(name),
            Target::Token(token) => Some(token).filter(|token| self.registered(*token)),
        };
        let server = token.ok_or(Error::Missing)?.server;
        if held >= OPEN_REQUESTS {
            return Err(Error::Limit);
        }
        let waiting = self
            .requests()
            .filter(|(_, request)| request.server == server && request.state == State::Queued)
            .count();
        if waiting >= QUEUE_DEPTH {
            return Err(Error::Busy);
        }
        let request = Request {
            client,
            server,
            state: State::Queued,
            deadline: Time(now.0.saturating_add(timeout_ms)),
            order: self.accepted,
            length: bytes.len(),
        };
        let sent = &mut self.processes.get_mut(client)?.sent;
        let key = sent.insert(request).ok_or(Error::Limit)?;
        let id = RequestId { client, key };
        self.store(id, bytes);
        self.accepted = self.accepted.wrapping_add(1);
        Ok((id, WakeSet::of(server.slot())))
    }

    /// Hands the server its oldest waiting request and copies the bytes, of
    /// which there are as many as returned. A request whose deadline has come
    /// is passed over and left to [`Self::expire`].
    pub fn take(
        &mut self,
        server: ProcessId,
        now: Time,
        into: &mut [u8; MESSAGE],
    ) -> Result<Option<(RequestId, usize)>, Error> {
        let found = self.look(server, now, into)?;
        if let Some((id, _)) = found {
            self.accept(server, id)?;
        }
        Ok(found)
    }

    /// What [`Self::take`] would hand out, which stays waiting: for a server
    /// that takes a request only once it has made its value.
    pub fn look(
        &self,
        server: ProcessId,
        now: Time,
        into: &mut [u8; MESSAGE],
    ) -> Result<Option<(RequestId, usize)>, Error> {
        self.processes.get(server)?;
        let oldest = self
            .requests()
            .filter(|(_, request)| {
                request.server == server && request.state == State::Queued && request.deadline > now
            })
            .min_by_key(|(_, request)| request.order)
            .map(|(id, _)| id);
        let Some(id) = oldest else {
            return Ok(None);
        };
        let mut all = self.requests();
        let found = all.find(|(other, _)| *other == id);
        let length = found.map(|(_, request)| request.length);
        let length = length.ok_or(Error::Stale)?;
        self.load(id, length, into);
        Ok(Some((id, length)))
    }

    /// Takes a request that [`Self::look`] showed. `Stale` if it no longer
    /// waits for this server.
    pub fn accept(&mut self, server: ProcessId, id: RequestId) -> Result<(), Error> {
        self.processes.get(server)?;
        let request = self.get_mut(id)?;
        if request.server != server || request.state != State::Queued {
            return Err(Error::Stale);
        }
        request.state = State::Serving;
        Ok(())
    }

    /// Whether the server can still reply to the request.
    pub fn open(&self, server: ProcessId, id: RequestId, now: Time) -> bool {
        self.requests().any(|(other, request)| {
            other == id
                && request.server == server
                && request.state == State::Serving
                && request.deadline > now
        })
    }

    /// Whether [`Self::take`] has a request for the server.
    pub fn waiting(&self, server: ProcessId, now: Time) -> bool {
        self.requests().any(|(_, request)| {
            request.server == server && request.state == State::Queued && request.deadline > now
        })
    }

    /// Stores the reply and wakes the client. It copies the bytes.
    ///
    /// `Stale` means that the reply is dropped for good: the request has ended,
    /// its client is gone, or it was not this server's to answer. `Timeout`
    /// means that the deadline has come, and [`Self::expire`] ends the request.
    /// `Invalid` for more than [`MESSAGE`] bytes, which leaves it open.
    pub fn reply(
        &mut self,
        server: ProcessId,
        id: RequestId,
        now: Time,
        bytes: &[u8],
    ) -> Result<WakeSet, Error> {
        self.processes.get(server)?;
        let request = self.get_mut(id)?;
        if request.server != server || request.state != State::Serving {
            return Err(Error::Stale);
        }
        if request.deadline <= now {
            return Err(Error::Timeout);
        }
        if bytes.len() > MESSAGE {
            return Err(Error::Invalid);
        }
        request.length = bytes.len();
        request.state = State::Ended(Ok(()));
        self.store(id, bytes);
        Ok(WakeSet::of(id.client.slot()))
    }

    /// The ending of the request, which frees it. `None` while it has not
    /// ended. A reply is copied to `into` and its length returned, else the
    /// ending is `Timeout` or `PeerGone`. `Stale` unless the caller is the
    /// client.
    pub fn take_reply(
        &mut self,
        caller: ProcessId,
        id: RequestId,
        into: &mut [u8; MESSAGE],
    ) -> Result<Option<Result<usize, Error>>, Error> {
        if caller != id.client {
            return Err(Error::Stale);
        }
        let request = self.get_mut(id)?;
        let State::Ended(status) = request.state else {
            return Ok(None);
        };
        let length = request.length;
        let ending = status.map(|()| {
            self.load(id, length, into);
            length
        });
        self.cancel(caller, id)?;
        Ok(Some(ending))
    }

    /// Forgets the request and any reply to it. The server never sees it if it
    /// has not taken it, and its reply gets `Stale` if it has. `Stale` unless
    /// the caller is the client.
    pub fn cancel(&mut self, caller: ProcessId, id: RequestId) -> Result<(), Error> {
        if caller != id.client {
            return Err(Error::Stale);
        }
        let sent = &mut self.processes.get_mut(id.client)?.sent;
        sent.remove(id.key).map(drop).ok_or(Error::Stale)
    }

    /// The earliest time at which [`Self::expire`] has something to do.
    pub fn next_deadline(&self) -> Option<Time> {
        self.requests()
            .filter(|(_, request)| request.pending())
            .map(|(_, request)| request.deadline)
            .min()
    }

    /// Ends every request whose deadline has come with `Timeout` and wakes its
    /// client. The deadline itself counts.
    pub fn expire(&mut self, now: Time) -> WakeSet {
        self.end_pending(Error::Timeout, |request| request.deadline <= now)
    }

    fn fail_requests(&mut self, server: ProcessId) -> WakeSet {
        self.end_pending(Error::PeerGone, |request| request.server == server)
    }

    fn end_pending(&mut self, error: Error, which: impl Fn(&Request) -> bool) -> WakeSet {
        let mut wake = WakeSet::EMPTY;
        for (slot, process) in self.processes.iter_mut() {
            for request in process.sent.values_mut() {
                if request.pending() && which(request) {
                    request.state = State::Ended(Err(error));
                    wake.insert(slot);
                }
            }
        }
        wake
    }

    fn find(&self, name: Name) -> Option<Token> {
        self.processes
            .values()
            .flat_map(|process| process.service.iter())
            .find(|(_, service)| service.name == name)
            .map(|(key, service)| Token {
                server: service.owner,
                key,
            })
    }

    fn registered(&self, token: Token) -> bool {
        self.processes
            .get(token.server)
            .is_ok_and(|process| process.service.iter().any(|(key, _)| key == token.key))
    }

    fn requests(&self) -> impl Iterator<Item = (RequestId, &Request)> {
        self.processes
            .values()
            .flat_map(|process| process.sent.iter())
            .map(|(key, request)| {
                let client = request.client;
                (RequestId { client, key }, request)
            })
    }

    /// Writes to the place of the record, which the caller has found under
    /// `id`. The caller has checked that `bytes` fits.
    fn store(&mut self, id: RequestId, bytes: &[u8]) {
        let value = self.values.get_mut(record_index(id));
        if let Some(to) = value.and_then(|value| value.get_mut(..bytes.len())) {
            to.copy_from_slice(bytes);
        }
    }

    /// Copies the first `length` bytes of the record's place into `into`.
    fn load(&self, id: RequestId, length: usize, into: &mut [u8; MESSAGE]) {
        let value = self.values.get(record_index(id));
        let from = value.and_then(|value| value.get(..length));
        if let Some((from, to)) = from.zip(into.get_mut(..length)) {
            to.copy_from_slice(from);
        }
    }

    fn get_mut(&mut self, id: RequestId) -> Result<&mut Request, Error> {
        let sent = &mut self.processes.get_mut(id.client)?.sent;
        sent.get_mut(id.key).ok_or(Error::Stale)
    }
}

fn record_index(id: RequestId) -> usize {
    id.client.slot() as usize * OPEN_REQUESTS + id.key.index()
}

#[cfg(test)]
mod tests;
