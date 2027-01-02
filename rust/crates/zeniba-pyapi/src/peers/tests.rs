//! Two processes that make streams and shared buffers, send their offers,
//! receive them, drop them and end, at random. After each step the ends, the
//! buffer handles and the memory in `zeniba-core` are those of a model that
//! knows who owns what.

extern crate std;

use core::num::NonZeroU64;
use std::vec::Vec;

use zeniba_core::codec::{Item, Writer};
use zeniba_core::{BUFFER_HANDLES, Generations, PAGE, STREAM_ENDS, Slot};

use super::*;
use crate::testing::Shared;

/// The largest buffer here, so that the pool always has room.
const LARGEST: usize = 3 * PAGE;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Side {
    Offered,
    Held,
    Closed,
    Gone,
}

#[derive(Clone, Copy)]
struct Stream {
    /// Which of the two processes made it, and in which of its lives.
    maker: (usize, u32),
    /// Whether the maker writes.
    writes: bool,
    mine: Side,
    theirs: Side,
    there: bool,
}

impl Stream {
    fn writer(&self) -> Side {
        if self.writes { self.mine } else { self.theirs }
    }

    fn reader(&self) -> Side {
        if self.writes { self.theirs } else { self.mine }
    }

    /// As `zeniba-core` frees a stream.
    fn settle(&mut self) {
        self.there &= !(self.reader() == Side::Gone && self.writer() != Side::Held);
    }

    fn close(&mut self, mine: bool) {
        let reads = mine != self.writes;
        let side = if mine {
            &mut self.mine
        } else {
            &mut self.theirs
        };
        *side = if reads { Side::Gone } else { Side::Closed };
        self.settle();
    }

    /// The maker gives up an offer.
    fn withdraw(&mut self) {
        if self.theirs == Side::Offered {
            self.there = false;
        }
    }

    fn refuse(&mut self) {
        if self.there && self.theirs == Side::Offered {
            self.theirs = Side::Gone;
            self.settle();
        }
    }

    fn accept(&mut self) {
        if self.there && self.theirs == Side::Offered {
            self.theirs = Side::Held;
        }
    }
}

struct Buffer {
    bytes: Vec<u8>,
    size: usize,
    sealed: bool,
}

/// One handle of `zeniba-core` for a buffer, which goes with its last one.
#[derive(Clone, Copy)]
struct Hold {
    buffer: usize,
    /// Which of the two processes has it, and in which of its lives.
    holder: (usize, u32),
    from: (usize, u32),
    offered: bool,
    there: bool,
}

/// What an offer is of.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Offered {
    Stream(usize),
    Grant(usize),
}

/// A buffer object of a process.
#[derive(Clone, Copy)]
struct Buffered {
    number: NonZeroU64,
    /// `None` for a grant that gave nothing any more when it was taken.
    hold: Option<usize>,
    /// The process made the buffer.
    made: bool,
}

/// An object of a process: the stream, and whether it is the maker's.
type Object = (NonZeroU64, usize, bool);

struct Pending {
    ask: Ask,
    /// The offers that went with it.
    sent: Vec<Offered>,
    deadline: Time,
    /// The life of the other process that it went to.
    to: u32,
    serial: u64,
    taken: bool,
    /// The offers in the reply.
    reply: Option<Vec<Offered>>,
}

struct Process {
    id: ProcessId,
    life: u32,
    peers: Peers,
    objects: u64,
    ends: Vec<Object>,
    offers: Vec<(NonZeroU64, Offered)>,
    buffers: Vec<Buffered>,
    pending: Option<Pending>,
    /// The calls that it has, each for the request of the other process in
    /// this life of it.
    calls: Vec<(NonZeroU64, u32, u64)>,
}

const NAMES: [&str; 2] = ["a", "b"];
const SLOTS: [Slot; 2] = [Slot::Foreground, Slot::Background0];

struct Model {
    ipc: Shared,
    ids: Generations,
    processes: Vec<Process>,
    streams: Vec<Stream>,
    buffers: Vec<Buffer>,
    holds: Vec<Hold>,
    now: u64,
    state: u64,
    /// The bytes that one stream takes in the pool.
    page: usize,
    /// How often each kind of thing happened.
    seen: [u32; 15],
    requests: u64,
}

impl Model {
    fn new(seed: u64) -> Self {
        let mut model = Self {
            ipc: Shared::default(),
            ids: Generations::new(),
            processes: Vec::new(),
            streams: Vec::new(),
            buffers: Vec::new(),
            holds: Vec::new(),
            now: 1,
            state: seed,
            page: 4096,
            seen: [0; 15],
            requests: 0,
        };
        for at in 0..2 {
            let process = model.start(at, 0);
            model.processes.push(process);
        }
        model
    }

    fn start(&mut self, at: usize, life: u32) -> Process {
        let id = self.ids.issue(SLOTS[at]);
        let mut ipc = self.ipc.lock();
        ipc.start(id).unwrap();
        ipc.requests.register(id, NAMES[at]).unwrap();
        Process {
            id,
            life,
            peers: Peers::new(),
            objects: 0,
            ends: Vec::new(),
            offers: Vec::new(),
            buffers: Vec::new(),
            pending: None,
            calls: Vec::new(),
        }
    }

    fn below(&mut self, n: usize) -> usize {
        self.state ^= self.state << 13;
        self.state ^= self.state >> 7;
        self.state ^= self.state << 17;
        (self.state % n as u64) as usize
    }

    /// The ends that `zeniba-core` counts for the process.
    fn count(&self, at: usize) -> usize {
        let life = self.processes[at].life;
        let mine = |stream: &&Stream| {
            let out = stream.theirs == Side::Offered;
            match stream.maker == (at, life) {
                true => out || stream.mine == Side::Held,
                // The other one made it for this life.
                false => stream.maker.0 != at && stream.theirs == Side::Held,
            }
        };
        self.streams
            .iter()
            .filter(|stream| stream.there)
            .filter(mine)
            .count()
    }

    fn life(&self, at: usize) -> (usize, u32) {
        (at, self.processes[at].life)
    }

    /// The buffer handles that `zeniba-core` counts for the process.
    fn count_holds(&self, at: usize) -> usize {
        let me = self.life(at);
        let mine = |hold: &&Hold| match hold.offered {
            true => hold.from == me,
            false => hold.holder == me,
        };
        self.holds
            .iter()
            .filter(|hold| hold.there)
            .filter(mine)
            .count()
    }

    /// Whether the process has room for all of these offers.
    fn fits(&self, at: usize, offered: &[Offered]) -> bool {
        let granted = offered
            .iter()
            .filter(|one| matches!(one, Offered::Grant(_)))
            .count();
        let places = crate::pipes::ENDS - self.processes[at].ends.len();
        let ends = (STREAM_ENDS - self.count(at)).min(places);
        let places = crate::pipes::HELD - self.processes[at].buffers.len();
        let buffers = (BUFFER_HANDLES - self.count_holds(at)).min(places);
        offered.len() - granted <= ends && granted <= buffers
    }

    /// The maker gives up an offer.
    fn withdraw(&mut self, one: Offered) {
        match one {
            Offered::Stream(stream) => self.streams[stream].withdraw(),
            Offered::Grant(hold) => {
                let hold = &mut self.holds[hold];
                hold.there &= !hold.offered;
            }
        }
    }

    /// The receiver cannot take it.
    fn refuse(&mut self, one: Offered) {
        match one {
            Offered::Stream(stream) => self.streams[stream].refuse(),
            Offered::Grant(hold) => {
                self.seen[10] += 1;
                let hold = &mut self.holds[hold];
                hold.there &= !hold.offered;
            }
        }
    }

    fn make_buffer(&mut self, at: usize) {
        let size = 1 + self.below(LARGEST);
        let room = self.count_holds(at) < BUFFER_HANDLES
            && self.processes[at].buffers.len() < crate::pipes::HELD;
        let number = next_object(&mut self.processes[at].objects);
        let mut ask = Ask::Buffer {
            number,
            size: size as u32,
        };
        let code = self.code(at, &mut ask);
        assert_eq!(code, if room { OK } else { 105 });
        if !room {
            return;
        }
        let me = self.life(at);
        self.buffers.push(Buffer {
            bytes: Vec::new(),
            size,
            sealed: false,
        });
        self.holds.push(Hold {
            buffer: self.buffers.len() - 1,
            holder: me,
            from: me,
            offered: false,
            there: true,
        });
        self.processes[at].buffers.push(Buffered {
            number,
            hold: Some(self.holds.len() - 1),
            made: true,
        });
    }

    /// One of the buffer objects of the process, half of the time one of those
    /// that `wanted` says.
    fn pick_object(&mut self, at: usize, wanted: fn(&Self, &Buffered) -> bool) -> Option<Buffered> {
        let mut all = self.processes[at].buffers.clone();
        if self.below(2) == 0 && all.iter().any(|object| wanted(self, object)) {
            all.retain(|object| wanted(self, object));
        }
        if all.is_empty() {
            return None;
        }
        Some(all[self.below(all.len())])
    }

    /// A buffer object that `zeniba-core` still has something for, with its
    /// buffer.
    fn pick_buffer(&mut self, at: usize, sealed: bool) -> Option<(NonZeroU64, usize)> {
        let wanted: fn(&Self, &Buffered) -> bool = match sealed {
            true => |model, object| {
                let hold = object.hold;
                hold.is_some_and(|hold| model.buffers[model.holds[hold].buffer].sealed)
            },
            false => |_, _| true,
        };
        let object = self.pick_object(at, wanted)?;
        Some((object.number, self.holds[object.hold?].buffer))
    }

    fn write(&mut self, at: usize) {
        let Some((buffer, of)) = self.pick_buffer(at, false) else {
            return;
        };
        let len = self.below(zeniba_core::BUFFER_COPY + 1);
        let mut chunk = [0; STREAM_COPY];
        for byte in &mut chunk[..len] {
            *byte = self.below(256) as u8;
        }
        self.processes[at].peers.chunks[0] = (chunk, len);
        let code = self.code(at, &mut Ask::Fill { buffer, slot: 0 });
        let model = &mut self.buffers[of];
        let room = model.size - model.bytes.len();
        if model.sealed || (room == 0 && len > 0) {
            assert_eq!(code, -22);
            return;
        }
        let count = len.min(room);
        assert_eq!(code, count as i32);
        model.bytes.extend_from_slice(&chunk[..count]);
    }

    fn seal(&mut self, at: usize) {
        let Some((buffer, of)) = self.pick_buffer(at, false) else {
            return;
        };
        let code = self.code(at, &mut Ask::Seal { buffer });
        let sealed = core::mem::replace(&mut self.buffers[of].sealed, true);
        assert_eq!(code, if sealed { BAD_VALUE } else { OK });
    }

    fn grant(&mut self, at: usize) {
        let Some((buffer, of)) = self.pick_buffer(at, true) else {
            return;
        };
        let offers = self.processes[at].offers.len() < OFFERS;
        let sealed = self.buffers[of].sealed;
        let room = self.count_holds(at) < BUFFER_HANDLES;
        let number = next_object(&mut self.processes[at].objects);
        let mut ask = Ask::Grant {
            buffer,
            to: To::Service(Name::new(NAMES[1 - at])),
            number,
        };
        let code = self.code(at, &mut ask);
        let expected = match (offers, sealed, room) {
            (false, ..) => 105,
            (_, false, _) => BAD_VALUE,
            (_, _, false) => 105,
            _ => OK,
        };
        assert_eq!(code, expected);
        if code != OK {
            return;
        }
        self.holds.push(Hold {
            buffer: of,
            holder: self.life(1 - at),
            from: self.life(at),
            offered: true,
            there: true,
        });
        let hold = Offered::Grant(self.holds.len() - 1);
        self.processes[at].offers.push((number, hold));
    }

    /// Reads a buffer as a view of it does.
    fn view(&mut self, at: usize) {
        let Some(object) = self.pick_object(at, |_, object| !object.made) else {
            return;
        };
        let held = self.processes[at].peers.pipes.buffer(object.number);
        let held = held.expect("the object is open");
        let Some(hold) = object.hold else {
            assert!(held.id.is_none());
            return;
        };
        let model = &self.buffers[self.holds[hold].buffer];
        let size = if object.made {
            model.size
        } else {
            model.bytes.len()
        };
        assert_eq!(
            (held.len as usize, held.size as usize, held.sealed),
            (model.bytes.len(), size, model.sealed)
        );
        let mut ipc = self.ipc.lock();
        let ipc = &mut *ipc;
        let mut got = Vec::new();
        loop {
            let mut into = [0; zeniba_core::BUFFER_COPY];
            let id = held.id.unwrap();
            let read = ipc.buffers.read(&ipc.pool, id, got.len(), &mut into);
            if !model.sealed {
                assert!(read.is_err());
                return;
            }
            let count = read.unwrap();
            if count == 0 {
                break;
            }
            got.extend_from_slice(&into[..count]);
        }
        assert_eq!(got, model.bytes);
        self.seen[11] += u32::from(!got.is_empty() && !object.made);
    }

    fn serve(&mut self, at: usize, ask: &mut Ask) -> Option<Outcome> {
        let now = Time(self.now);
        let process = &mut self.processes[at];
        let (id, peers, objects) = (process.id, &mut process.peers, &mut process.objects);
        let mut timer = None;
        let mut wake = WakeSet::EMPTY;
        let mut ipc = self.ipc.lock();
        peers.serve(&mut ipc, id, now, ask, &mut timer, true, &mut wake, objects)
    }

    fn code(&mut self, at: usize, ask: &mut Ask) -> i32 {
        match self.serve(at, ask) {
            Some(Outcome::Code(code)) => code,
            _ => panic!("no code"),
        }
    }

    fn make(&mut self, at: usize) {
        let writes = self.below(2) == 0;
        let room = self.count(at) < STREAM_ENDS
            && self.processes[at].offers.len() < OFFERS
            && self.processes[at].ends.len() < crate::pipes::ENDS;
        let process = &mut self.processes[at];
        let numbers = (
            next_object(&mut process.objects),
            next_object(&mut process.objects),
        );
        let mut ask = Ask::Stream {
            to: To::Service(Name::new(NAMES[1 - at])),
            writer: writes,
            capacity: 4096,
            numbers,
        };
        let code = self.code(at, &mut ask);
        assert_eq!(code, if room { OK } else { 105 });
        if room {
            let stream = self.streams.len();
            self.streams.push(Stream {
                maker: (at, self.processes[at].life),
                writes,
                mine: Side::Held,
                theirs: Side::Offered,
                there: true,
            });
            self.processes[at].ends.push((numbers.0, stream, true));
            let offer = Offered::Stream(stream);
            self.processes[at].offers.push((numbers.1, offer));
        }
    }

    /// Closes an end, a buffer or an offer, as `close` and a collection do.
    fn close(&mut self, at: usize) {
        let ends = self.processes[at].ends.len();
        let offers = ends + self.processes[at].offers.len();
        let all = offers + self.processes[at].buffers.len();
        if all == 0 {
            return;
        }
        let pick = self.below(all);
        let process = &mut self.processes[at];
        if pick < ends {
            let (number, stream, mine) = process.ends.remove(pick);
            process.peers.close(number);
            // An end that is over holds nothing.
            if self.streams[stream].there {
                self.streams[stream].close(mine);
            }
        } else if pick < offers {
            let (number, offer) = process.offers.remove(pick - ends);
            process.peers.close(number);
            self.withdraw(offer);
        } else {
            let object = process.buffers.remove(pick - offers);
            process.peers.close(object.number);
            if let Some(hold) = object.hold {
                self.holds[hold].there = false;
            }
        }
        self.tidy(at);
    }

    fn tidy(&mut self, at: usize) {
        let process = &mut self.processes[at];
        let mut ipc = self.ipc.lock();
        let _ = process.peers.tidy(&mut ipc, process.id);
    }

    /// Puts some of the offers that are for the other process in the outbox.
    /// Gives their places in the table, and whether one is for an earlier life
    /// of it.
    fn pack(&mut self, at: usize) -> (Vec<(NonZeroU64, Offered)>, bool) {
        let count = self.below(3);
        let mut chosen: Vec<(NonZeroU64, Offered)> = Vec::new();
        let mut stale = false;
        for _ in 0..count {
            let offers = self.processes[at].offers.len();
            if offers == 0 {
                break;
            }
            let pick = self.below(offers);
            let offer = self.processes[at].offers[pick];
            if !chosen.contains(&offer) {
                chosen.push(offer);
            }
        }
        let receiver = self.processes_id(1 - at);
        let process = &mut self.processes[at];
        let mut bytes = [0; MESSAGE];
        let mut writer = Writer::new(&mut bytes);
        writer.put(Item::List(chosen.len() as u16)).unwrap();
        let mut going = [None; OFFERS];
        for ((number, _), going) in chosen.iter().zip(&mut going) {
            let mut offers = process.peers.pipes.offers();
            let offer = offers.find(|offer| offer.number == *number).unwrap();
            writer.put(Item::Handle(offer.handle)).unwrap();
            *going = Some(*number);
            stale |= offer.peer != receiver;
        }
        writer.put(Item::End).unwrap();
        process.peers.outbox_len = writer.finish().unwrap();
        process.peers.outbox = bytes;
        process.peers.going = going;
        (chosen, stale)
    }

    fn processes_id(&self, at: usize) -> ProcessId {
        self.processes[at].id
    }

    fn request(&mut self, at: usize) {
        if self.processes[at].pending.is_some() {
            return;
        }
        let (chosen, stale) = self.pack(at);
        let mut ask = Ask::Request {
            name: Name::new(NAMES[1 - at]),
            timeout_ms: 1000,
            sent: None,
        };
        match self.serve(at, &mut ask) {
            None => assert!(!stale),
            // The name has another process now, and nothing is sent.
            Some(Outcome::Code(code)) => {
                assert!(stale && code == 104, "{code}");
                return;
            }
            Some(Outcome::Bool(_)) => panic!("no request"),
        }
        let to = self.processes[1 - at].life;
        self.requests += 1;
        let serial = self.requests;
        let process = &mut self.processes[at];
        process.offers.retain(|offer| !chosen.contains(offer));
        process.pending = Some(Pending {
            to,
            serial,
            ask,
            sent: chosen.iter().map(|offer| offer.1).collect(),
            deadline: Time(self.now + 1000),
            taken: false,
            reply: None,
        });
    }

    /// The program takes the ends of the value that it has made, or does not
    /// make it. It may close an end or the `Call` again before the value is
    /// taken from `zeniba-core`. Says whether the `Call` is still open.
    fn taken(&mut self, at: usize, offered: &[Offered], call: Option<NonZeroU64>) -> bool {
        let numbers = self.processes[at].peers.held();
        self.processes[at].peers.taken();
        let mut closed = [false; OFFERS];
        for (number, closed) in numbers.iter().zip(&mut closed).take(offered.len()) {
            if self.below(3) == 0 {
                self.processes[at].peers.close(number.unwrap());
                *closed = true;
                self.seen[8] += 1;
            }
        }
        let call = call.filter(|_| self.below(4) == 0);
        if let Some(call) = call {
            self.processes[at].peers.close(call);
            self.seen[9] += 1;
        }
        let process = &mut self.processes[at];
        let now = Time(self.now);
        let mut ipc = self.ipc.lock();
        process.peers.commit(&mut ipc, process.id, now);
        drop(ipc);
        for ((&number, &one), closed) in numbers.iter().flatten().zip(offered).zip(closed) {
            match one {
                Offered::Stream(stream) => {
                    self.streams[stream].accept();
                    if !closed {
                        self.processes[at].ends.push((number, stream, false));
                    } else if self.streams[stream].there {
                        self.streams[stream].close(false);
                    }
                }
                Offered::Grant(hold) => {
                    let taken = self.holds[hold].there && self.holds[hold].offered;
                    self.seen[12] += u32::from(taken);
                    self.seen[13] += u32::from(!taken);
                    self.seen[14] += u32::from(closed);
                    if taken {
                        self.holds[hold].offered = false;
                        self.holds[hold].there = !closed;
                    }
                    if !closed {
                        self.processes[at].buffers.push(Buffered {
                            number,
                            hold: taken.then_some(hold),
                            made: false,
                        });
                    }
                }
            }
        }
        self.tidy(at);
        let mut kept = self.processes[at].peers.calls.iter().flatten();
        assert!(!kept.any(|(number, _)| Some(*number) == call));
        call.is_none()
    }

    /// The client looks for its reply, or gives the request up.
    fn poll(&mut self, at: usize, give_up: bool) {
        let Some(mut pending) = self.processes[at].pending.take() else {
            return;
        };
        if give_up {
            let process = &mut self.processes[at];
            let mut wake = WakeSet::EMPTY;
            let mut ipc = self.ipc.lock();
            abandon(&mut ipc, process.id, &pending.ask, None, &mut wake);
            drop(ipc);
            for one in pending.reply.take().into_iter().flatten() {
                self.refuse(one);
                self.seen[0] += 1;
            }
            for one in pending.sent {
                self.withdraw(one);
            }
            return;
        }
        let reply = pending.reply.as_deref().unwrap_or_default();
        let fits = self.fits(at, reply);
        let outcome = self.serve(at, &mut pending.ask);
        let Some(Outcome::Code(code)) = outcome else {
            assert!(outcome.is_none());
            self.processes[at].pending = Some(pending);
            return;
        };
        match pending.reply {
            Some(offered) if !fits => {
                assert_eq!(code, 105);
                for one in offered {
                    self.refuse(one);
                    self.seen[1] += 1;
                }
            }
            Some(offered) => {
                assert_eq!(code, OK);
                if self.below(3) > 0 {
                    self.seen[2] += u32::from(!offered.is_empty());
                    self.taken(at, &offered, None);
                } else {
                    // No memory for the value.
                    let process = &mut self.processes[at];
                    let mut wake = WakeSet::EMPTY;
                    let mut ipc = self.ipc.lock();
                    process.peers.lose(&mut ipc, process.id, &mut wake);
                    drop(ipc);
                    for one in offered {
                        self.refuse(one);
                        self.seen[3] += 1;
                    }
                }
            }
            None => {
                // A timeout, or the server has ended.
                assert!(code == 110 || code == 104, "{code}");
                for one in pending.sent {
                    self.withdraw(one);
                }
            }
        }
    }

    fn receive(&mut self, at: usize) {
        let other = 1 - at;
        let now = Time(self.now);
        let life = self.processes[at].life;
        let waits = self.processes[other]
            .pending
            .as_ref()
            .is_some_and(|p| !p.taken && p.reply.is_none() && p.deadline > now && p.to == life);
        let sent = self.processes[other].pending.as_ref();
        let sent = sent.map(|p| p.sent.clone()).unwrap_or_default();
        let fits = self.fits(at, &sent);
        let call = next_object(&mut self.processes[at].objects);
        let mut ask = Ask::Recv {
            service: NonZeroU64::MAX,
            call,
            timeout_ms: None,
            deadline: None,
        };
        let outcome = self.serve(at, &mut ask);
        if !waits {
            assert!(outcome.is_none());
            return;
        }
        let life = self.processes[other].life;
        let pending = self.processes[other].pending.as_ref().unwrap();
        let (offered, serial) = (pending.sent.clone(), pending.serial);
        if !fits {
            assert!(matches!(outcome, Some(Outcome::Code(105))));
            self.processes[other].pending.as_mut().unwrap().taken = true;
            for one in offered {
                self.refuse(one);
                self.seen[4] += 1;
            }
            return;
        }
        assert!(matches!(outcome, Some(Outcome::Code(OK))));
        match self.below(6) {
            // No memory for the value: the request stays.
            0 => self.seen[5] += 1,
            // Its time is over before it is taken from `zeniba-core`.
            1 => {
                self.pass();
                self.taken(at, &[], None);
            }
            _ => {
                self.processes[other].pending.as_mut().unwrap().taken = true;
                self.seen[6] += u32::from(!offered.is_empty());
                if self.taken(at, &offered, Some(call)) {
                    self.processes[at].calls.push((call, life, serial));
                }
            }
        }
    }

    fn reply(&mut self, at: usize) {
        let other = 1 - at;
        if self.processes[at].calls.is_empty() {
            return;
        }
        let pick = self.below(self.processes[at].calls.len());
        let (call, life, serial) = self.processes[at].calls[pick];
        let (chosen, stale) = self.pack(at);
        let client = &self.processes[other];
        let now = Time(self.now);
        let open = client.life == life
            && client
                .pending
                .as_ref()
                .is_some_and(|p| p.serial == serial && p.deadline > now);
        // The request that the call answers, whoever has the slot now.
        let entry = self.processes[at].peers.calls.iter().flatten();
        let known = entry.clone().any(|(number, _)| *number == call);
        let mut ask = Ask::Reply { call };
        let outcome = self.serve(at, &mut ask);
        let replied = match outcome {
            Some(Outcome::Bool(replied)) => replied,
            // An offer for another process than the client.
            Some(Outcome::Code(code)) => {
                assert_eq!(code, BAD_OFFER);
                return;
            }
            None => panic!("a reply waits"),
        };
        assert_eq!(replied, open && known, "stale {stale}");
        self.processes[at].calls.remove(pick);
        let process = &mut self.processes[at];
        process.offers.retain(|offer| !chosen.contains(offer));
        let offered: Vec<Offered> = chosen.iter().map(|offer| offer.1).collect();
        match replied {
            true => {
                let grants = offered.iter().any(|one| matches!(one, Offered::Grant(_)));
                self.processes[other].pending.as_mut().unwrap().reply = Some(offered);
                // The replier may end before the client looks.
                if grants && self.below(2) == 0 {
                    self.finish(at);
                }
            }
            false => {
                for one in offered {
                    self.withdraw(one);
                    self.seen[7] += 1;
                }
            }
        }
    }

    fn pass(&mut self) {
        self.now += 1500;
        let _ = self.ipc.lock().expire(Time(self.now));
    }

    fn finish(&mut self, at: usize) {
        let (id, life) = (self.processes[at].id, self.processes[at].life);
        let _ = self.ipc.lock().close_all(id).unwrap();
        for stream in self.streams.iter_mut().filter(|stream| stream.there) {
            if stream.maker == (at, life) {
                if stream.theirs == Side::Offered {
                    stream.there = false;
                } else if stream.mine == Side::Held {
                    stream.mine = Side::Gone;
                }
            } else if stream.maker.0 != at && matches!(stream.theirs, Side::Offered | Side::Held) {
                stream.theirs = Side::Gone;
            }
            stream.settle();
        }
        for hold in &mut self.holds {
            let theirs = hold.offered && hold.from == (at, life);
            hold.there &= hold.holder != (at, life) && !theirs;
        }
        self.processes[at] = self.start(at, life + 1);
    }

    fn check(&self, step: usize) {
        let ipc = self.ipc.lock();
        for (at, process) in self.processes.iter().enumerate() {
            let count = STREAM_ENDS - ipc.streams.room(process.id);
            assert_eq!(count, self.count(at), "ends of {at} after step {step}");
            let count = BUFFER_HANDLES - ipc.buffers.room(process.id);
            assert_eq!(count, self.count_holds(at), "buffers of {at}, step {step}");
        }
        let held = |buffer: usize| {
            self.holds
                .iter()
                .any(|hold| hold.there && hold.buffer == buffer)
        };
        let buffers = self.buffers.iter().enumerate();
        let buffers = buffers.filter(|(at, _)| held(*at));
        let buffers: usize = buffers.map(|(_, b)| b.size.div_ceil(PAGE) * PAGE).sum();
        let blocks = self
            .streams
            .iter()
            .filter(|stream| stream.there && stream.reader() != Side::Gone);
        assert_eq!(
            ipc.pool.used(),
            blocks.count() * self.page + buffers,
            "memory after step {step}"
        );
    }
}

#[test]
fn the_ends_and_the_offers_are_those_of_a_model() {
    let mut seen = [0; 15];
    for seed in 1..=800u64 {
        let mut model = Model::new(seed.wrapping_mul(0x9E37_79B9_7F4A_7C15));
        for step in 0..600 {
            let at = model.below(2);
            match model.below(60) {
                0..=7 => model.make(at),
                8..=12 => model.close(at),
                13..=18 => model.request(at),
                19..=24 => model.poll(at, false),
                25 => model.poll(at, true),
                26..=31 => model.receive(at),
                32..=36 => model.reply(at),
                37..=38 => model.pass(),
                39 => model.finish(at),
                40..=44 => model.make_buffer(at),
                45..=49 => model.write(at),
                50..=52 => model.seal(at),
                53..=56 => model.grant(at),
                _ => model.view(at),
            }
            model.check(step);
        }
        for (all, one) in seen.iter_mut().zip(model.seen) {
            *all += one;
        }
        // Both end, and nothing is left.
        model.finish(0);
        model.finish(1);
        assert_eq!(model.ipc.lock().pool.used(), 0, "seed {seed}");
    }
    assert!(seen.iter().all(|&count| count > 20), "{seen:?}");
}
