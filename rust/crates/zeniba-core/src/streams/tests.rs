extern crate std;

use std::vec;
use std::vec::Vec;

use super::*;
use crate::{Generations, PAGE, Slot};

const FG: Slot = Slot::Foreground;
const WK: Slot = Slot::Background0;
/// Pages of the smallest stream.
const SMALL: u16 = (STREAM_MIN / PAGE) as u16;

/// Room for 16 streams of the smallest size.
fn memory() -> Vec<u8> {
    vec![0; 16 * STREAM_MIN]
}

struct Bench<'m> {
    generations: Generations,
    streams: Streams,
    pool: Pool<'m>,
}

impl<'m> Bench<'m> {
    fn new(memory: &'m mut [u8]) -> Self {
        Self {
            generations: Generations::new(),
            streams: Streams::new(),
            pool: Pool::new(memory),
        }
    }

    fn launch(&mut self, slot: Slot) -> ProcessId {
        let process = self.generations.issue(slot);
        self.streams.start(process).unwrap();
        process
    }

    fn create(
        &mut self,
        creator: ProcessId,
        own: StreamEnd,
        peer: ProcessId,
    ) -> (StreamId, [u8; HANDLE]) {
        self.streams
            .create(&mut self.pool, creator, own, STREAM_MIN, peer)
            .unwrap()
    }

    /// A stream from the first process to the second, both ends taken.
    fn pair(&mut self, from: ProcessId, to: ProcessId) -> (StreamId, StreamId) {
        let (writer, handle) = self.create(from, StreamEnd::Writer, to);
        let (reader, end) = self.streams.accept(to, &handle).unwrap();
        assert_eq!(end, StreamEnd::Reader);
        (writer, reader)
    }

    fn write(&mut self, id: StreamId, bytes: &[u8]) -> Result<(usize, WakeSet), Error> {
        self.streams.write(&mut self.pool, id, bytes)
    }

    fn read(&mut self, id: StreamId, into: &mut [u8]) -> Result<(usize, WakeSet), Error> {
        self.streams.read(&self.pool, id, into)
    }

    fn close(&mut self, id: StreamId) -> Result<WakeSet, Error> {
        self.streams.close(&mut self.pool, id)
    }

    fn kill(&mut self, process: ProcessId) -> WakeSet {
        self.streams.close_all(&mut self.pool, process).unwrap()
    }

    fn used(&self) -> u16 {
        self.pool.used_pages().0
    }
}

fn pattern(at: usize) -> u8 {
    (at % 251) as u8
}

#[test]
fn bytes_arrive_in_order_across_the_end_of_the_ring() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let from = bench.launch(FG);
    let to = bench.launch(WK);
    let (writer, reader) = bench.pair(from, to);
    let (mut sent, mut got) = (0, 0);
    while got < 3 * STREAM_MIN {
        let chunk: [u8; 700] = core::array::from_fn(|at| pattern(sent + at));
        match bench.write(writer, &chunk) {
            Ok((count, _)) => {
                assert!(count <= STREAM_COPY);
                sent += count;
            }
            Err(error) => assert_eq!(error, Error::Busy),
        }
        let mut into = [0; 300];
        let (count, _) = bench.read(reader, &mut into).unwrap();
        for byte in &into[..count] {
            assert_eq!(*byte, pattern(got));
            got += 1;
        }
    }
}

#[test]
fn full_and_empty_wake_the_other_side_only_when_it_may_wait() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let from = bench.launch(FG);
    let to = bench.launch(WK);
    let (writer, reader) = bench.pair(from, to);
    let mut into = [0; 100];
    assert_eq!(bench.read(reader, &mut into), Err(Error::Busy));
    let bytes = [1; STREAM_COPY + 1];
    assert_eq!(bench.write(writer, &bytes), Ok((512, WakeSet::of(WK))));
    for _ in 1..STREAM_MIN / STREAM_COPY {
        assert_eq!(bench.write(writer, &bytes), Ok((512, WakeSet::EMPTY)));
    }
    assert_eq!(bench.write(writer, &bytes), Err(Error::Busy));
    assert_eq!(bench.write(writer, &[]), Ok((0, WakeSet::EMPTY)));
    assert_eq!(bench.read(reader, &mut into), Ok((100, WakeSet::of(FG))));
    assert_eq!(bench.read(reader, &mut into), Ok((100, WakeSet::EMPTY)));
    assert_eq!(bench.write(writer, &bytes), Ok((200, WakeSet::EMPTY)));
    assert_eq!(bench.write(writer, &bytes), Err(Error::Busy));
    // A writer that may wait hears of the end of the reader.
    assert_eq!(bench.close(reader), Ok(WakeSet::of(FG)));
    assert_eq!(bench.used(), 0);
    assert_eq!(bench.write(writer, &bytes), Err(Error::PeerGone));
    assert_eq!(bench.read(reader, &mut into), Err(Error::Stale));
    assert_eq!(bench.close(writer), Ok(WakeSet::EMPTY));
    assert_eq!(bench.write(writer, &bytes), Err(Error::Stale));
}

#[test]
fn the_reader_gets_the_rest_and_then_the_end_or_peer_gone() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let from = bench.launch(FG);
    let to = bench.launch(WK);
    let (closing, first) = bench.pair(from, to);
    let (dying, second) = bench.pair(from, to);
    let mut into = [0; 8];
    assert!(bench.write(closing, &[1, 2]).is_ok());
    // The reader has something to read, so it does not wait.
    assert_eq!(bench.close(closing), Ok(WakeSet::EMPTY));
    assert_eq!(bench.close(closing), Err(Error::Stale));
    assert!(bench.write(dying, &[3]).is_ok());
    assert_eq!(bench.kill(from), WakeSet::EMPTY);

    assert_eq!(bench.read(first, &mut into), Ok((2, WakeSet::EMPTY)));
    assert_eq!(into[..2], [1, 2]);
    assert_eq!(bench.read(first, &mut into), Ok((0, WakeSet::EMPTY)));
    assert_eq!(bench.read(second, &mut into), Ok((1, WakeSet::EMPTY)));
    assert_eq!(into[0], 3);
    assert_eq!(bench.read(second, &mut into), Err(Error::PeerGone));
    assert_eq!(bench.used(), 2 * SMALL);
    assert_eq!(bench.close(first), Ok(WakeSet::EMPTY));
    assert_eq!(bench.kill(to), WakeSet::EMPTY);
    assert_eq!(bench.used(), 0);
    assert_eq!(bench.streams.streams.iter().count(), 0);
}

#[test]
fn a_waiting_reader_hears_of_the_end_of_the_writer() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let from = bench.launch(FG);
    let to = bench.launch(WK);
    let (closing, first) = bench.pair(from, to);
    let (dying, _) = bench.pair(from, to);
    assert_eq!(bench.close(closing), Ok(WakeSet::of(WK)));
    assert_eq!(bench.kill(from), WakeSet::of(WK));
    let mut into = [0; 8];
    assert_eq!(bench.read(first, &mut into), Ok((0, WakeSet::EMPTY)));
    assert_eq!(bench.write(dying, &[1]), Err(Error::Stale));
}

#[test]
fn only_the_process_that_was_offered_an_end_gets_it() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let third = bench.launch(Slot::Repl);
    let (reader, handle) = bench.create(creator, StreamEnd::Reader, peer);
    for caller in [creator, third] {
        assert_eq!(bench.streams.accept(caller, &handle), Err(Error::Stale));
    }
    let mut made_up = handle;
    made_up[2] += 1;
    assert_eq!(bench.streams.accept(peer, &made_up), Err(Error::Stale));
    let zeros = [0; HANDLE];
    assert_eq!(bench.streams.accept(peer, &zeros), Err(Error::Stale));
    let (writer, end) = bench.streams.accept(peer, &handle).unwrap();
    assert_eq!(end, StreamEnd::Writer);
    assert_eq!(bench.streams.accept(peer, &handle), Err(Error::Stale));

    let mut into = [0; 8];
    assert_eq!(bench.write(reader, &[1]), Err(Error::Invalid));
    assert_eq!(bench.read(writer, &mut into), Err(Error::Invalid));
    assert_eq!(bench.read(reader, &mut []), Err(Error::Invalid));
    // An id that claims the stream for a process without an end of it.
    let forged = StreamId {
        process: third,
        key: writer.key,
    };
    assert_eq!(bench.write(forged, &[1]), Err(Error::Stale));
    assert_eq!(bench.close(forged), Err(Error::Stale));

    assert_eq!(bench.close(reader), Ok(WakeSet::EMPTY));
    assert_eq!(bench.close(writer), Ok(WakeSet::EMPTY));
    assert_eq!(bench.used(), 0);
    let (_, next) = bench.create(creator, StreamEnd::Reader, peer);
    assert_ne!(next, handle);
    assert_eq!(bench.streams.accept(peer, &handle), Err(Error::Stale));
}

#[test]
fn an_offer_that_nobody_took_ends_with_its_creator() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let (writer, first) = bench.create(creator, StreamEnd::Writer, peer);
    let (_, second) = bench.create(creator, StreamEnd::Reader, peer);
    let (closed, third) = bench.create(creator, StreamEnd::Writer, peer);
    assert!(bench.write(writer, &[1]).is_ok());
    assert_eq!(bench.close(closed), Ok(WakeSet::EMPTY));
    assert_eq!(bench.used(), 3 * SMALL);
    assert_eq!(bench.kill(creator), WakeSet::EMPTY);
    assert_eq!(bench.used(), 0);
    for handle in [first, second, third] {
        assert_eq!(bench.streams.accept(peer, &handle), Err(Error::Stale));
    }
}

#[test]
fn an_offer_to_a_process_that_dies_is_a_dead_peer() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let (writer, _) = bench.create(creator, StreamEnd::Writer, peer);
    let (reader, _) = bench.create(creator, StreamEnd::Reader, peer);
    let (closed, _) = bench.create(creator, StreamEnd::Writer, peer);
    assert_eq!(bench.close(closed), Ok(WakeSet::EMPTY));
    // The reading creator may wait for bytes. The writing one has room.
    assert_eq!(bench.kill(peer), WakeSet::of(FG));
    assert_eq!(bench.used(), SMALL);
    let mut into = [0; 8];
    assert_eq!(bench.write(writer, &[1]), Err(Error::PeerGone));
    assert_eq!(bench.read(reader, &mut into), Err(Error::PeerGone));
    assert_eq!(bench.streams.streams.iter().count(), 2);
    assert_eq!(bench.kill(creator), WakeSet::EMPTY);
    assert_eq!(bench.used(), 0);
    assert_eq!(bench.streams.streams.iter().count(), 0);
}

#[test]
fn a_writer_may_close_before_the_reader_takes_its_end() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let (writer, handle) = bench.create(creator, StreamEnd::Writer, peer);
    assert_eq!(bench.write(writer, &[5]), Ok((1, WakeSet::EMPTY)));
    assert_eq!(bench.close(writer), Ok(WakeSet::EMPTY));
    let (reader, _) = bench.streams.accept(peer, &handle).unwrap();
    // The creator is done with it, and its end no longer matters.
    assert_eq!(bench.kill(creator), WakeSet::EMPTY);
    let mut into = [0; 8];
    assert_eq!(bench.read(reader, &mut into), Ok((1, WakeSet::EMPTY)));
    assert_eq!(into[0], 5);
    assert_eq!(bench.read(reader, &mut into), Ok((0, WakeSet::EMPTY)));
    assert_eq!(bench.close(reader), Ok(WakeSet::EMPTY));
    assert_eq!(bench.used(), 0);
}

#[test]
fn limits_and_bad_arguments() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let dead = bench.launch(Slot::Repl);
    assert_eq!(bench.kill(dead), WakeSet::EMPTY);
    for (capacity, other, error) in [
        (STREAM_MIN - 1, peer, Error::Invalid),
        (STREAM_MAX + 1, peer, Error::Invalid),
        (STREAM_MIN, creator, Error::Invalid),
        (STREAM_MIN, dead, Error::PeerGone),
    ] {
        let got =
            bench
                .streams
                .create(&mut bench.pool, creator, StreamEnd::Writer, capacity, other);
        assert_eq!(got, Err(error));
    }
    let got = bench
        .streams
        .create(&mut bench.pool, dead, StreamEnd::Writer, STREAM_MIN, peer);
    assert_eq!(got, Err(Error::Stale));

    for _ in 0..STREAM_ENDS {
        let _ = bench.create(creator, StreamEnd::Writer, peer);
    }
    let got = bench.streams.create(
        &mut bench.pool,
        creator,
        StreamEnd::Writer,
        STREAM_MIN,
        peer,
    );
    assert_eq!(got, Err(Error::Limit));
    // Offers do not count for the one they are made to.
    let (_, offered) = bench.create(peer, StreamEnd::Writer, creator);
    assert_eq!(bench.streams.accept(creator, &offered), Err(Error::Limit));
    for _ in 1..STREAM_ENDS {
        let _ = bench.create(peer, StreamEnd::Writer, creator);
    }
    // All 16 streams of this memory are in use.
    assert_eq!(bench.used(), 16 * SMALL);
    let third = bench.launch(Slot::Repl);
    let got = bench
        .streams
        .create(&mut bench.pool, third, StreamEnd::Writer, STREAM_MIN, peer);
    assert_eq!(got, Err(Error::Busy));
    let _ = bench.kill(creator);
    let _ = bench.kill(peer);
    assert_eq!(bench.used(), 0);
}

#[test]
fn an_offer_refused_for_the_limit_can_be_accepted_later() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let ids: Vec<StreamId> = (0..STREAM_ENDS)
        .map(|_| bench.create(peer, StreamEnd::Writer, creator).0)
        .collect();
    let (_, handle) = bench.create(creator, StreamEnd::Writer, peer);
    assert_eq!(bench.streams.accept(peer, &handle), Err(Error::Limit));
    assert_eq!(bench.close(ids[0]), Ok(WakeSet::EMPTY));
    // The closed writer still has an offer out, which counts for its creator.
    assert_eq!(bench.streams.accept(peer, &handle), Err(Error::Limit));
    assert_eq!(bench.streams.withdraw(&mut bench.pool, ids[0]), Ok(()));
    assert!(bench.streams.accept(peer, &handle).is_ok());
}

#[test]
fn a_full_writer_hears_of_a_reader_that_dies_before_it_accepts() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let (writer, _) = bench.create(creator, StreamEnd::Writer, peer);
    let bytes = [1; STREAM_COPY];
    for _ in 0..STREAM_MIN / STREAM_COPY {
        assert!(bench.write(writer, &bytes).is_ok());
    }
    assert_eq!(bench.write(writer, &bytes), Err(Error::Busy));
    assert_eq!(bench.kill(peer), WakeSet::of(FG));
    assert_eq!(bench.write(writer, &bytes), Err(Error::PeerGone));
    assert_eq!(bench.used(), 0);
}

#[test]
fn a_replacement_of_the_peer_cannot_accept_the_old_handle() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let (_, handle) = bench.create(creator, StreamEnd::Writer, peer);
    let _ = bench.kill(peer);
    let next = bench.launch(WK);
    assert_eq!(bench.streams.accept(next, &handle), Err(Error::Stale));
}

#[test]
fn an_old_id_stays_stale_after_its_record_is_used_again() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let from = bench.launch(FG);
    let to = bench.launch(WK);
    let (old, reader) = bench.pair(from, to);
    let _ = bench.close(old).unwrap();
    let _ = bench.close(reader).unwrap();
    let (new, _) = bench.pair(from, to);
    // The same entry under another sequence number.
    assert_ne!(new.key, old.key);
    assert_eq!(bench.write(old, &[1]), Err(Error::Stale));
    assert_eq!(bench.close(old), Err(Error::Stale));
    assert_eq!(
        bench.streams.withdraw(&mut bench.pool, old),
        Err(Error::Stale)
    );
    assert!(bench.write(new, &[1]).is_ok());
}

#[test]
fn a_reading_creator_may_close_before_the_writer_accepts() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let (reader, handle) = bench.create(creator, StreamEnd::Reader, peer);
    assert_eq!(bench.close(reader), Ok(WakeSet::EMPTY));
    assert_eq!(bench.used(), 0);
    assert_eq!(bench.streams.accept(peer, &handle), Err(Error::Stale));
}

#[test]
fn only_an_offer_that_waits_can_be_withdrawn_and_only_by_its_creator() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let (writer, handle) = bench.create(creator, StreamEnd::Writer, peer);
    let (closed, later) = bench.create(creator, StreamEnd::Writer, peer);
    assert_eq!(bench.close(closed), Ok(WakeSet::EMPTY));
    for id in [writer, closed] {
        assert_eq!(bench.streams.withdraw(&mut bench.pool, id), Ok(()));
        assert_eq!(
            bench.streams.withdraw(&mut bench.pool, id),
            Err(Error::Stale)
        );
    }
    assert_eq!(bench.used(), 0);
    for handle in [handle, later] {
        assert_eq!(bench.streams.accept(peer, &handle), Err(Error::Stale));
    }

    let (writer, handle) = bench.create(creator, StreamEnd::Writer, peer);
    let (reader, _) = bench.streams.accept(peer, &handle).unwrap();
    for (id, error) in [(writer, Error::Busy), (reader, Error::Stale)] {
        assert_eq!(bench.streams.withdraw(&mut bench.pool, id), Err(error));
    }
    assert!(bench.write(writer, &[1]).is_ok());
}
