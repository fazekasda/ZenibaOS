//! Two processes that make streams, send their offers, receive them, drop
//! them and end, at random. After each step the ends and the memory in
//! `zeniba-core` are those of a model that knows who owns what.

extern crate std;

use core::num::NonZeroU64;
use std::vec::Vec;

use zeniba_core::codec::{Item, Writer};
use zeniba_core::{Generations, STREAM_ENDS, Slot};

use super::*;
use crate::testing::Shared;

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

/// An object of a process: the stream, and whether it is the maker's.
type Object = (NonZeroU64, usize, bool);

struct Pending {
    ask: Ask,
    /// The streams whose offers went with it.
    sent: Vec<usize>,
    deadline: Time,
    /// The life of the other process that it went to.
    to: u32,
    serial: u64,
    taken: bool,
    /// The streams whose offers are in the reply.
    reply: Option<Vec<usize>>,
}

struct Process {
    id: ProcessId,
    life: u32,
    peers: Peers,
    objects: u64,
    ends: Vec<Object>,
    offers: Vec<(NonZeroU64, usize)>,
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
    now: u64,
    state: u64,
    /// The bytes that one stream takes in the pool.
    page: usize,
    /// How often each kind of thing happened.
    seen: [u32; 10],
    requests: u64,
}

impl Model {
    fn new(seed: u64) -> Self {
        let mut model = Self {
            ipc: Shared::default(),
            ids: Generations::new(),
            processes: Vec::new(),
            streams: Vec::new(),
            now: 1,
            state: seed,
            page: 4096,
            seen: [0; 10],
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

    fn room(&self, at: usize) -> usize {
        let places = crate::pipes::ENDS - self.processes[at].ends.len();
        (STREAM_ENDS - self.count(at)).min(places)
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
            self.processes[at].offers.push((numbers.1, stream));
        }
    }

    /// Closes an end or an offer, as `close` and a collection do.
    fn close(&mut self, at: usize) {
        let ends = self.processes[at].ends.len();
        let all = ends + self.processes[at].offers.len();
        if all == 0 {
            return;
        }
        let pick = self.below(all);
        let process = &mut self.processes[at];
        match pick.checked_sub(ends) {
            None => {
                let (number, stream, mine) = process.ends.remove(pick);
                process.peers.close(number);
                // An end that is over holds nothing.
                if self.streams[stream].there {
                    self.streams[stream].close(mine);
                }
            }
            Some(pick) => {
                let (number, stream) = process.offers.remove(pick);
                process.peers.close(number);
                self.streams[stream].withdraw();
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
    fn pack(&mut self, at: usize) -> (Vec<(NonZeroU64, usize)>, bool) {
        let count = self.below(3);
        let mut chosen = Vec::new();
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
    fn taken(&mut self, at: usize, offered: &[usize], call: Option<NonZeroU64>) -> bool {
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
        for ((number, &stream), closed) in numbers.iter().flatten().zip(offered).zip(closed) {
            self.streams[stream].accept();
            if !closed {
                self.processes[at].ends.push((*number, stream, false));
            } else if self.streams[stream].there {
                self.streams[stream].close(false);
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
            for stream in pending.reply.take().into_iter().flatten() {
                self.streams[stream].refuse();
                self.seen[0] += 1;
            }
            for stream in pending.sent {
                self.streams[stream].withdraw();
            }
            return;
        }
        let room = self.room(at);
        let outcome = self.serve(at, &mut pending.ask);
        let Some(Outcome::Code(code)) = outcome else {
            assert!(outcome.is_none());
            self.processes[at].pending = Some(pending);
            return;
        };
        match pending.reply {
            Some(offered) if offered.len() > room => {
                assert_eq!(code, 105);
                for stream in offered {
                    self.streams[stream].refuse();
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
                    for stream in offered {
                        self.streams[stream].refuse();
                        self.seen[3] += 1;
                    }
                }
            }
            None => {
                // A timeout, or the server has ended.
                assert!(code == 110 || code == 104, "{code}");
                for stream in pending.sent {
                    self.streams[stream].withdraw();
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
        let room = self.room(at);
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
        if offered.len() > room {
            assert!(matches!(outcome, Some(Outcome::Code(105))));
            self.processes[other].pending.as_mut().unwrap().taken = true;
            for stream in offered {
                self.streams[stream].refuse();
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
        let offered: Vec<usize> = chosen.iter().map(|offer| offer.1).collect();
        match replied {
            true => self.processes[other].pending.as_mut().unwrap().reply = Some(offered),
            false => {
                for stream in offered {
                    self.streams[stream].withdraw();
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
        self.processes[at] = self.start(at, life + 1);
    }

    fn check(&self, step: usize) {
        let ipc = self.ipc.lock();
        for (at, process) in self.processes.iter().enumerate() {
            let count = STREAM_ENDS - ipc.streams.room(process.id);
            assert_eq!(count, self.count(at), "ends of {at} after step {step}");
        }
        let blocks = self
            .streams
            .iter()
            .filter(|stream| stream.there && stream.reader() != Side::Gone);
        assert_eq!(
            ipc.pool.used(),
            blocks.count() * self.page,
            "memory after step {step}"
        );
    }
}

#[test]
fn the_ends_and_the_offers_are_those_of_a_model() {
    let mut seen = [0; 10];
    for seed in 1..=400u64 {
        let mut model = Model::new(seed.wrapping_mul(0x9E37_79B9_7F4A_7C15));
        for step in 0..600 {
            let at = model.below(2);
            match model.below(40) {
                0..=7 => model.make(at),
                8..=12 => model.close(at),
                13..=18 => model.request(at),
                19..=24 => model.poll(at, false),
                25 => model.poll(at, true),
                26..=31 => model.receive(at),
                32..=36 => model.reply(at),
                37..=38 => model.pass(),
                _ => model.finish(at),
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
