//! The drive of a process whose task may not touch the volume (`DESIGN.md` of
//! this crate). A call is kept and answered `Later`. The task carries it to
//! the owner of the volume and brings the reply back, and the VM then makes
//! the same call again.

use zeniba_py::{Answer, Files, Stat};

use super::files::FULL;

/// Bytes that one read carries. The VM asks again for the rest of a piece.
pub const CHUNK: usize = 512;
/// Calls of one process that are kept: one of the program and one of a call
/// from outside, which can wait for files at the same time, and one that has
/// been given up and not yet forgotten.
pub const OPEN: usize = 3;
const EIO: i32 = 5;
/// The numbers of operations of the drive, as `Platform::files` asks.
const FIRST: u32 = 1 << 31;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Call {
    Stat,
    Read { mark: u32, offset: u32, len: u16 },
}

/// One call of [`Files`], for the owner of the volume.
#[derive(Clone, Copy, Debug)]
pub struct Ask {
    path: [u8; FULL],
    len: u16,
    pub call: Call,
}

impl Ask {
    /// `None` for a path that is longer than an app can name.
    fn new(path: &[u8], call: Call) -> Option<Self> {
        let mut kept = [0; FULL];
        kept.get_mut(..path.len())?.copy_from_slice(path);
        Some(Self {
            path: kept,
            len: path.len() as u16,
            call,
        })
    }

    /// From the root of the drive.
    pub fn path(&self) -> &[u8] {
        self.path.get(..usize::from(self.len)).unwrap_or_default()
    }

    fn same(&self, other: &Self) -> bool {
        self.call == other.call && self.path() == other.path()
    }

    /// What the owner of the volume replies. Its drive answers at once.
    pub fn reply<D: Files>(&self, drive: &mut D) -> Reply {
        match self.call {
            Call::Stat => match drive.stat(self.path()) {
                Answer::Now(stat) => Reply::Stat(stat),
                Answer::Failed(errno) => Reply::Failed(errno),
                Answer::Later(_) => Reply::Failed(EIO),
            },
            Call::Read { mark, offset, len } => {
                let mut data = [0; CHUNK];
                let Some(into) = data.get_mut(..usize::from(len)) else {
                    return Reply::Failed(EIO);
                };
                match drive.read(self.path(), mark, offset, into) {
                    Answer::Now(count) if count <= into.len() => Reply::Read {
                        data,
                        len: count as u16,
                    },
                    Answer::Failed(errno) => Reply::Failed(errno),
                    Answer::Now(_) | Answer::Later(_) => Reply::Failed(EIO),
                }
            }
        }
    }
}

#[derive(Clone, Copy, Debug)]
#[allow(clippy::large_enum_variant, reason = "no allocator")]
pub enum Reply {
    Stat(Stat),
    Read { data: [u8; CHUNK], len: u16 },
    Failed(i32),
}

#[derive(Clone, Copy)]
#[allow(clippy::large_enum_variant, reason = "no allocator")]
enum State {
    /// The task has not taken it yet.
    Kept,
    Sent,
    Replied(Reply),
}

#[derive(Clone, Copy)]
struct Open {
    operation: u32,
    ask: Ask,
    state: State,
}

/// The calls of one process. Its operation numbers are its own, so a reply is
/// for the process and the number together.
pub struct Remote {
    open: [Option<Open>; OPEN],
    /// Goes on from one process to the next, so that no reply for a call of an
    /// old one is taken.
    count: u32,
    /// The operation of the call that is made again, if the next one is.
    resumed: Option<u32>,
}

impl Remote {
    pub const fn new() -> Self {
        Self {
            open: [const { None }; OPEN],
            count: 0,
            resumed: None,
        }
    }

    /// Forgets the calls of the last process, without building a new value on
    /// the stack: the replies make it large.
    pub fn clear(&mut self) {
        self.open.fill(None);
        self.resumed = None;
    }

    /// The operations of the calls that are kept, for the sweep: a call that
    /// the program no longer expects is told to [`Remote::forget`].
    pub fn operations(&self) -> [Option<u32>; OPEN] {
        self.open.map(|open| open.map(|open| open.operation))
    }

    /// Drops a call that was given up, with its reply if that has come. A
    /// reply that comes later finds nothing.
    pub fn forget(&mut self, operation: u32) {
        for place in &mut self.open {
            if place.is_some_and(|open| open.operation == operation) {
                *place = None;
            }
        }
    }

    /// A call that is to be carried to the volume, with its operation.
    pub fn take(&mut self) -> Option<(u32, Ask)> {
        let open = self
            .open
            .iter_mut()
            .flatten()
            .find(|open| matches!(open.state, State::Kept))?;
        open.state = State::Sent;
        Some((open.operation, open.ask))
    }

    /// The task could not send what it took: it takes it again later.
    pub fn keep(&mut self, operation: u32) {
        if let Some(open) = self.sent(operation) {
            open.state = State::Kept;
        }
    }

    /// The reply for an operation. `true` when it was under way: the task then
    /// delivers the operation to the process.
    pub fn reply(&mut self, operation: u32, reply: Reply) -> bool {
        match self.sent(operation) {
            Some(open) => {
                open.state = State::Replied(reply);
                true
            }
            None => false,
        }
    }

    fn sent(&mut self, operation: u32) -> Option<&mut Open> {
        self.open
            .iter_mut()
            .flatten()
            .find(|open| open.operation == operation && matches!(open.state, State::Sent))
    }

    /// The reply to this call, or what the VM gets while there is none.
    fn call<T>(&mut self, path: &[u8], call: Call) -> Result<Reply, Answer<T>> {
        let resumed = self.resumed.take();
        let Some(ask) = Ask::new(path, call) else {
            return Err(Answer::Failed(EIO));
        };
        // Only the call that is made again gets a reply: an equal one of
        // another frame, or a later one, is a call of its own.
        let same = |open: &Option<Open>| {
            open.is_some_and(|open| Some(open.operation) == resumed && open.ask.same(&ask))
        };
        if let Some(place) = self.open.iter_mut().find(|open| same(open))
            && let Some(open) = *place
        {
            return match open.state {
                State::Replied(reply) => {
                    *place = None;
                    Ok(reply)
                }
                State::Kept | State::Sent => Err(Answer::Later(open.operation)),
            };
        }
        // A reply that nobody fetched goes: that wait was given up. One that
        // did not go would be asked again.
        let unfetched =
            |open: &Option<Open>| open.is_none_or(|open| matches!(open.state, State::Replied(_)));
        let free = self.open.iter().position(Option::is_none);
        let free = free.or_else(|| self.open.iter().position(unfetched));
        let Some(place) = free.and_then(|at| self.open.get_mut(at)) else {
            return Err(Answer::Failed(EIO));
        };
        let operation = FIRST | self.count;
        self.count = self.count.wrapping_add(1) & !FIRST;
        *place = Some(Open {
            operation,
            ask,
            state: State::Kept,
        });
        Err(Answer::Later(operation))
    }
}

impl Default for Remote {
    fn default() -> Self {
        Self::new()
    }
}

impl Files for Remote {
    fn resume(&mut self, operation: Option<u32>) {
        self.resumed = operation;
    }

    fn stat(&mut self, path: &[u8]) -> Answer<Stat> {
        match self.call(path, Call::Stat) {
            Ok(Reply::Stat(stat)) => Answer::Now(stat),
            Ok(Reply::Failed(errno)) => Answer::Failed(errno),
            Ok(Reply::Read { .. }) => Answer::Failed(EIO),
            Err(answer) => answer,
        }
    }

    fn read(&mut self, path: &[u8], mark: u32, offset: u32, into: &mut [u8]) -> Answer<usize> {
        let len = into.len().min(CHUNK) as u16;
        match self.call(path, Call::Read { mark, offset, len }) {
            Ok(Reply::Read { data, len }) => {
                let count = usize::from(len);
                match (data.get(..count), into.get_mut(..count)) {
                    (Some(from), Some(into)) => {
                        into.copy_from_slice(from);
                        Answer::Now(count)
                    }
                    _ => Answer::Failed(EIO),
                }
            }
            Ok(Reply::Failed(errno)) => Answer::Failed(errno),
            Ok(Reply::Stat(_)) => Answer::Failed(EIO),
            Err(answer) => answer,
        }
    }
}

#[cfg(test)]
mod tests;
