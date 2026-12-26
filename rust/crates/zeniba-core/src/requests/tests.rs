//! The cases of V1's `host_ipc.c`, by meaning. Its cases about operation
//! handles, the lock and the wrap of a 32-bit clock have no counterpart here.

extern crate std;

use super::*;
use crate::{Generations, PROCESSES, Slot, valid_name};

const FG: Slot = Slot::Foreground;
const WK: Slot = Slot::Background0;

/// The ending of a request, with the first byte of a reply.
type Ending = Option<Result<(u8, usize), Error>>;

struct Bench {
    generations: Generations,
    requests: Requests,
    now: Time,
}

impl Bench {
    fn new() -> Self {
        Self {
            generations: Generations::new(),
            requests: Requests::new(),
            now: Time(1000),
        }
    }

    fn launch(&mut self, slot: Slot) -> ProcessId {
        let process = self.generations.issue(slot);
        self.requests.start(process).unwrap();
        process
    }

    /// One byte value, repeated.
    fn send(
        &mut self,
        client: ProcessId,
        token: Token,
        value: u8,
        length: usize,
        timeout_ms: u64,
    ) -> Result<RequestId, Error> {
        let bytes = [value; MESSAGE];
        let target = Target::Token(token);
        self.requests
            .request(client, target, &bytes[..length], self.now, timeout_ms)
            .map(|(id, _)| id)
    }

    /// The next request, as its id, first byte and length.
    fn take(&mut self, server: ProcessId) -> Option<(RequestId, u8, usize)> {
        let mut into = [0; MESSAGE];
        let taken = self.requests.take(server, self.now, &mut into).unwrap();
        taken.map(|(id, length)| (id, into[0], length))
    }

    fn reply(
        &mut self,
        server: ProcessId,
        id: RequestId,
        value: u8,
        length: usize,
    ) -> Result<WakeSet, Error> {
        let bytes = [value; MESSAGE];
        self.requests.reply(server, id, self.now, &bytes[..length])
    }

    fn result(&mut self, id: RequestId) -> Result<Ending, Error> {
        let mut into = [0; MESSAGE];
        let ending = self.requests.take_reply(id.client(), id, &mut into)?;
        Ok(ending.map(|ending| ending.map(|length| (into[0], length))))
    }
}

/// A client and a server that holds the name `weather`.
fn pair() -> (Bench, ProcessId, ProcessId, Token) {
    let mut bench = Bench::new();
    let client = bench.launch(FG);
    let server = bench.launch(WK);
    let token = bench.requests.register(server, "weather").unwrap();
    (bench, client, server, token)
}

#[test]
fn names() {
    for good in ["weather", "a.b-c_9", "abcdefghijklmnop"] {
        assert!(Name::parse(good).is_some(), "{good}");
    }
    assert!(valid_name("weather") && !valid_name("Weather"));
    for bad in [
        "",
        "Weather",
        "9lives",
        "we ather",
        "a\0",
        "abcdefghijklmnopq",
    ] {
        assert!(Name::parse(bad).is_none(), "{bad}");
    }
}

#[test]
fn registrations() {
    let (mut bench, client, server, token) = pair();
    let requests = &mut bench.requests;
    assert_eq!(requests.lookup("weather"), Some(token));
    assert_eq!(requests.lookup("clock"), None);
    assert_eq!(requests.register(client, "weather"), Err(Error::Busy));
    assert_eq!(requests.register(server, "other"), Err(Error::Invalid));
    assert_eq!(requests.register(client, "Bad"), Err(Error::Invalid));
    let clock = requests.register(client, "clock").unwrap();
    assert_eq!(requests.lookup("clock"), Some(clock));
    assert_eq!(requests.unregister(server), Ok(WakeSet::EMPTY));
    assert_eq!(requests.unregister(server), Err(Error::Missing));
    assert_eq!(requests.lookup("weather"), None);
    assert_eq!(bench.send(client, token, 1, 4, 100), Err(Error::Missing));
    let again = bench.requests.register(server, "weather").unwrap();
    assert_ne!(again, token);
    assert_eq!(bench.send(client, token, 1, 4, 100), Err(Error::Missing));
    let by_name = bench.requests.request(
        client,
        Target::Name("weather"),
        &[],
        bench.now,
        TIMEOUT_DEFAULT_MS,
    );
    assert!(by_name.is_ok());
}

#[test]
fn a_round_trip_with_replies_in_reverse_order() {
    let (mut bench, client, server, token) = pair();
    let first = bench.send(client, token, 0x11, 3, 1000).unwrap();
    let second = bench.send(client, token, 0x22, MESSAGE, 1000).unwrap();
    assert_ne!(first, second);
    assert_eq!(bench.take(server), Some((first, 0x11, 3)));
    assert_eq!(bench.take(server), Some((second, 0x22, MESSAGE)));
    assert_eq!(bench.take(server), None);
    assert_eq!(bench.result(first), Ok(None));
    assert_eq!(
        bench.reply(server, second, 0xb2, MESSAGE),
        Ok(WakeSet::of(FG))
    );
    assert_eq!(bench.reply(server, second, 0xb3, 1), Err(Error::Stale));
    assert_eq!(bench.reply(server, first, 0xa1, 7), Ok(WakeSet::of(FG)));
    assert_eq!(bench.result(first), Ok(Some(Ok((0xa1, 7)))));
    assert_eq!(bench.result(second), Ok(Some(Ok((0xb2, MESSAGE)))));
    assert_eq!(bench.result(first), Err(Error::Stale));
    assert_eq!(bench.requests.next_deadline(), None);
}

#[test]
fn refused_arguments_hold_nothing() {
    let (mut bench, client, server, token) = pair();
    let long = [0; MESSAGE + 1];
    let requests = &mut bench.requests;
    let target = Target::Token(token);
    for (bytes, timeout_ms) in [(&long[..], 1), (&[], 0), (&[], TIMEOUT_MAX_MS + 1)] {
        let refused = requests.request(client, target, bytes, bench.now, timeout_ms);
        assert_eq!(refused, Err(Error::Invalid));
    }
    assert_eq!(requests.next_deadline(), None);
    let id = bench.send(client, token, 1, 1, TIMEOUT_MAX_MS).unwrap();
    let _ = bench.take(server);
    assert_eq!(
        bench.requests.reply(server, id, bench.now, &long),
        Err(Error::Invalid)
    );
    assert!(bench.reply(server, id, 2, 1).is_ok());
}

#[test]
fn full_queue_and_the_limit_of_each_client() {
    let (mut bench, client, server, token) = pair();
    // Two from each, and the next one is refused BUSY, not LIMIT.
    for from in [client, client, server, server] {
        bench.send(from, token, 1, 1, 1000).unwrap();
    }
    assert_eq!(bench.send(client, token, 5, 1, 1000), Err(Error::Busy));
    while bench.take(server).is_some() {}
    // Taken requests leave the queue but stay with their client.
    bench.send(client, token, 6, 1, 1000).unwrap();
    bench.send(client, token, 7, 1, 1000).unwrap();
    assert_eq!(bench.send(client, token, 8, 1, 1000), Err(Error::Limit));
    bench.send(server, token, 9, 1, 1000).unwrap();
    bench.send(server, token, 10, 1, 1000).unwrap();
}

#[test]
fn every_process_has_its_own_records() {
    let mut bench = Bench::new();
    let processes: [ProcessId; PROCESSES] = Slot::ALL.map(|slot| bench.launch(slot));
    let tokens = ["a", "b", "c", "d"].into_iter().zip(processes);
    let tokens: std::vec::Vec<Token> = tokens
        .map(|(name, process)| bench.requests.register(process, name).unwrap())
        .collect();
    for (client, token) in processes.into_iter().zip(tokens) {
        for _ in 0..OPEN_REQUESTS {
            bench.send(client, token, 1, MESSAGE, 1000).unwrap();
        }
    }
}

#[test]
fn timeouts_while_queued_and_while_serving() {
    let (mut bench, client, server, token) = pair();
    let serving = bench.send(client, token, 1, 1, 50).unwrap();
    assert!(bench.take(server).is_some());
    let queued = bench.send(client, token, 2, 1, 50).unwrap();
    bench.now.0 += 49;
    assert!(bench.requests.expire(bench.now).is_empty());
    bench.now.0 += 2;
    assert_eq!(bench.requests.expire(bench.now), WakeSet::of(FG));
    assert!(bench.requests.expire(bench.now).is_empty());
    for id in [serving, queued] {
        assert_eq!(bench.result(id), Ok(Some(Err(Error::Timeout))));
    }
    assert_eq!(bench.reply(server, serving, 9, 1), Err(Error::Stale));
    assert_eq!(bench.take(server), None);
}

/// The deadline holds for a take and a reply that come before `expire`.
#[test]
fn deadlines_without_expire() {
    let (mut bench, client, server, token) = pair();
    let early = bench.send(client, token, 1, 1, 50).unwrap();
    bench.now.0 += 49;
    assert_eq!(bench.take(server), Some((early, 1, 1)));
    assert!(bench.reply(server, early, 0x10, 1).is_ok());

    let late = bench.send(client, token, 2, 1, 50).unwrap();
    let live = bench.send(client, token, 3, 1, 5000).unwrap();
    bench.now.0 += 50;
    assert_eq!(bench.take(server), Some((live, 3, 1)));
    assert_eq!(bench.take(server), None);
    assert_eq!(bench.requests.next_deadline(), Some(bench.now));
    assert_eq!(bench.requests.expire(bench.now), WakeSet::of(FG));
    assert_eq!(bench.result(late), Ok(Some(Err(Error::Timeout))));

    let slow = bench.send(client, token, 4, 1, 20).unwrap();
    assert!(bench.take(server).is_some());
    bench.now.0 += 20;
    assert_eq!(bench.reply(server, slow, 0x50, 1), Err(Error::Timeout));
    assert_eq!(bench.result(slow), Ok(None));
    assert_eq!(bench.requests.expire(bench.now), WakeSet::of(FG));
    assert_eq!(bench.reply(server, slow, 0x51, 1), Err(Error::Stale));
    assert_eq!(bench.result(slow), Ok(Some(Err(Error::Timeout))));
    assert_eq!(bench.result(early), Ok(Some(Ok((0x10, 1)))));
}

#[test]
fn a_stopped_server_and_a_new_one_under_its_name() {
    let (mut bench, client, old, token) = pair();
    let serving = bench.send(client, token, 1, 1, 5000).unwrap();
    assert!(bench.take(old).is_some());
    let queued = bench.send(client, token, 2, 1, 5000).unwrap();
    assert_eq!(bench.requests.close_all(old), Ok(WakeSet::of(FG)));
    assert_eq!(bench.requests.lookup("weather"), None);
    assert_eq!(bench.send(client, token, 3, 1, 5000), Err(Error::Missing));

    let new = bench.launch(WK);
    let fresh = bench.requests.register(new, "weather").unwrap();
    assert_ne!(fresh, token);
    assert_eq!(bench.send(client, token, 4, 1, 5000), Err(Error::Missing));
    assert_eq!(bench.reply(old, serving, 5, 1), Err(Error::Stale));
    assert_eq!(bench.reply(new, serving, 5, 1), Err(Error::Stale));
    assert_eq!(bench.take(new), None);
    for id in [serving, queued] {
        assert_eq!(bench.result(id), Ok(Some(Err(Error::PeerGone))));
    }
    let next = bench.send(client, fresh, 6, 1, 5000).unwrap();
    assert_eq!(bench.take(new), Some((next, 6, 1)));
}

#[test]
fn a_stopped_client() {
    let (mut bench, old, server, token) = pair();
    let taken = bench.send(old, token, 1, 1, 5000).unwrap();
    assert!(bench.take(server).is_some());
    let queued = bench.send(old, token, 2, 1, 5000).unwrap();
    assert_eq!(bench.requests.close_all(old), Ok(WakeSet::EMPTY));
    let new = bench.launch(FG);
    assert_eq!(bench.reply(server, taken, 9, 1), Err(Error::Stale));
    assert_eq!(bench.take(server), None);
    assert_eq!(bench.result(queued), Err(Error::Stale));
    assert_eq!(bench.send(old, token, 3, 1, 5000), Err(Error::Stale));
    let next = bench.send(new, token, 3, 1, 5000).unwrap();
    // The entry of the old request is in use again.
    assert_ne!(next, taken);
    assert_eq!(bench.take(server), Some((next, 3, 1)));
}

/// A client that takes nothing keeps its endings and no more than its records.
#[test]
fn a_client_that_does_not_run() {
    let (mut bench, client, server, token) = pair();
    let ids: [RequestId; OPEN_REQUESTS] =
        [1, 2, 3, 4].map(|value| bench.send(client, token, value, 1, 100).unwrap());
    for id in &ids[..3] {
        assert!(bench.take(server).is_some());
        assert!(bench.reply(server, *id, 0xa0, 1).is_ok());
    }
    bench.now.0 += 200;
    let _ = bench.requests.expire(bench.now);
    assert_eq!(bench.send(client, token, 9, 1, 100), Err(Error::Limit));
    for id in &ids[..3] {
        assert_eq!(bench.result(*id), Ok(Some(Ok((0xa0, 1)))));
    }
    assert_eq!(bench.result(ids[3]), Ok(Some(Err(Error::Timeout))));
}

#[test]
fn cancel_and_unregister() {
    let (mut bench, client, server, token) = pair();
    let taken = bench.send(client, token, 1, 1, 5000).unwrap();
    let queued = bench.send(client, token, 2, 1, 5000).unwrap();
    assert_eq!(bench.take(server), Some((taken, 1, 1)));
    assert_eq!(bench.requests.cancel(client, taken), Ok(()));
    assert_eq!(bench.requests.cancel(client, taken), Err(Error::Stale));
    assert_eq!(bench.requests.cancel(client, queued), Ok(()));
    assert_eq!(bench.reply(server, taken, 3, 1), Err(Error::Stale));
    assert_eq!(bench.take(server), None);

    let owed = bench.send(client, token, 5, 1, 5000).unwrap();
    assert_eq!(bench.requests.unregister(server), Ok(WakeSet::of(FG)));
    assert_eq!(bench.result(owed), Ok(Some(Err(Error::PeerGone))));
}

#[test]
fn only_the_server_replies() {
    let (mut bench, client, server, token) = pair();
    let id = bench.send(client, token, 1, 1, 5000).unwrap();
    // Not before it was taken, and never anyone else.
    assert_eq!(bench.reply(server, id, 2, 1), Err(Error::Stale));
    assert!(bench.take(server).is_some());
    assert_eq!(bench.reply(client, id, 2, 1), Err(Error::Stale));
    assert!(bench.reply(server, id, 2, 1).is_ok());
}

#[test]
fn a_server_cannot_end_the_request_of_its_client() {
    let (mut bench, client, server, token) = pair();
    let id = bench.send(client, token, 1, 1, 5000).unwrap();
    assert_eq!(bench.take(server), Some((id, 1, 1)));
    let mut into = [0; MESSAGE];
    let requests = &mut bench.requests;
    assert_eq!(requests.cancel(server, id), Err(Error::Stale));
    assert_eq!(
        requests.take_reply(server, id, &mut into),
        Err(Error::Stale)
    );
    assert!(bench.reply(server, id, 2, 1).is_ok());
    let requests = &mut bench.requests;
    assert_eq!(requests.cancel(server, id), Err(Error::Stale));
    assert_eq!(
        requests.take_reply(server, id, &mut into),
        Err(Error::Stale)
    );
    assert_eq!(into, [0; MESSAGE]);
    assert_eq!(bench.result(id), Ok(Some(Ok((2, 1)))));
}
