extern crate std;

use std::vec;
use std::vec::Vec;

use super::*;
use crate::{BUFFER_PER_PROCESS, BUFFER_TOTAL, Generations, PAGE, Slot};

const FG: Slot = Slot::Foreground;
const WK: Slot = Slot::Background0;

/// Lent memory with more room than all buffers may take. It may hold anything.
fn memory() -> Vec<u8> {
    vec![0xee; BUFFER_TOTAL + 8 * PAGE]
}

struct Bench<'m> {
    generations: Generations,
    buffers: Buffers,
    pool: Pool<'m>,
}

impl<'m> Bench<'m> {
    fn new(memory: &'m mut [u8]) -> Self {
        Self {
            generations: Generations::new(),
            buffers: Buffers::new(),
            pool: Pool::new(memory),
        }
    }

    fn launch(&mut self, slot: Slot) -> ProcessId {
        let process = self.generations.issue(slot);
        self.buffers.start(process).unwrap();
        process
    }

    fn create(&mut self, creator: ProcessId, size: usize) -> Result<BufferId, Error> {
        self.buffers.create(&mut self.pool, creator, size)
    }

    /// A sealed buffer of these bytes.
    fn sealed(&mut self, creator: ProcessId, bytes: &[u8]) -> BufferId {
        let id = self.create(creator, bytes.len().max(1)).unwrap();
        self.fill(id, bytes);
        self.buffers.seal(id).unwrap();
        id
    }

    fn fill(&mut self, id: BufferId, mut bytes: &[u8]) {
        while !bytes.is_empty() {
            let count = self.write(id, bytes).unwrap();
            bytes = &bytes[count..];
        }
    }

    fn write(&mut self, id: BufferId, bytes: &[u8]) -> Result<usize, Error> {
        self.buffers.write(&mut self.pool, id, bytes)
    }

    fn read(&mut self, id: BufferId, offset: usize, into: &mut [u8]) -> Result<usize, Error> {
        self.buffers.read(&self.pool, id, offset, into)
    }

    /// Grants to `peer`, which accepts.
    fn share(&mut self, id: BufferId, peer: ProcessId) -> BufferId {
        let handle = self.buffers.grant(id, peer).unwrap();
        self.buffers.accept(peer, &handle).unwrap()
    }

    fn close(&mut self, id: BufferId) -> Result<(), Error> {
        self.buffers.close(&mut self.pool, id)
    }

    fn withdraw(&mut self, caller: ProcessId, handle: &[u8; HANDLE]) -> Result<(), Error> {
        self.buffers.withdraw(&mut self.pool, caller, handle)
    }

    fn kill(&mut self, process: ProcessId) {
        self.buffers.close_all(&mut self.pool, process).unwrap();
    }

    fn used(&self) -> u16 {
        self.pool.used_pages().0
    }
}

fn pattern(at: usize) -> u8 {
    (at % 251) as u8
}

#[test]
fn written_in_pieces_then_sealed_then_read_by_range() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let id = bench.create(creator, 5000).unwrap();
    let bytes: Vec<u8> = (0..5000).map(pattern).collect();
    let mut into = [0; 700];
    assert_eq!(bench.write(id, &bytes), Ok(BUFFER_COPY));
    assert_eq!(bench.buffers.length(id), Ok(BUFFER_COPY));
    assert_eq!(bench.read(id, 0, &mut into), Err(Error::Invalid));
    assert_eq!(bench.buffers.grant(id, creator), Err(Error::Invalid));
    bench.fill(id, &bytes[BUFFER_COPY..]);
    assert_eq!(bench.write(id, &[1]), Err(Error::Invalid));
    assert_eq!(bench.write(id, &[]), Ok(0));
    assert_eq!(bench.buffers.seal(id), Ok(()));
    assert_eq!(bench.buffers.seal(id), Err(Error::Invalid));
    assert_eq!(bench.write(id, &[]), Err(Error::Invalid));
    assert_eq!(bench.buffers.length(id), Ok(5000));
    for offset in [0, 1000, 1023, 1024, 4700] {
        let count = bench.read(id, offset, &mut into).unwrap();
        assert_eq!(count, (5000 - offset).min(BUFFER_COPY));
        assert_eq!(into[..count], bytes[offset..offset + count]);
    }
    assert_eq!(bench.read(id, 5000, &mut into), Ok(0));
    assert_eq!(bench.read(id, usize::MAX, &mut into), Ok(0));
    assert_eq!(bench.read(id, 0, &mut []), Ok(0));
}

/// The block holds old bytes past the length, and past the size.
#[test]
fn a_buffer_sealed_early_shows_only_what_was_written() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let id = bench.create(creator, 3000).unwrap();
    assert_eq!(bench.write(id, &[7; 10]), Ok(10));
    bench.buffers.seal(id).unwrap();
    assert_eq!(bench.buffers.length(id), Ok(10));
    let mut into = [0; 32];
    assert_eq!(bench.read(id, 0, &mut into), Ok(10));
    assert_eq!(into[..10], [7; 10]);
    assert_eq!(into[10..], [0; 22]);
    assert_eq!(bench.read(id, 10, &mut into), Ok(0));

    // A full buffer takes no more, although its page has room.
    let full = bench.create(creator, 3).unwrap();
    assert_eq!(bench.write(full, &[1, 2, 3, 4]), Ok(3));
    assert_eq!(bench.write(full, &[4]), Err(Error::Invalid));
}

#[test]
fn only_the_process_that_was_granted_gets_it_once() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let third = bench.launch(Slot::Repl);
    let id = bench.sealed(creator, &[1, 2, 3]);
    let handle = bench.buffers.grant(id, peer).unwrap();
    for caller in [creator, third] {
        assert_eq!(bench.buffers.accept(caller, &handle), Err(Error::Stale));
    }
    let mut made_up = handle;
    made_up[2] = made_up[2].wrapping_add(1);
    assert_eq!(bench.buffers.accept(peer, &made_up), Err(Error::Stale));
    assert_eq!(bench.buffers.accept(peer, &[0; HANDLE]), Err(Error::Stale));
    let theirs = bench.buffers.accept(peer, &handle).unwrap();
    assert_eq!(bench.buffers.accept(peer, &handle), Err(Error::Stale));
    let mut into = [0; 8];
    assert_eq!(bench.read(theirs, 0, &mut into), Ok(3));
    assert_eq!(into[..3], [1, 2, 3]);
    // A reader cannot write, and an id of another process gives nothing.
    assert_eq!(bench.write(theirs, &[1]), Err(Error::Invalid));
    let forged = BufferId {
        process: third,
        key: theirs.key,
    };
    assert_eq!(bench.read(forged, 0, &mut into), Err(Error::Stale));
    assert_eq!(bench.close(forged), Err(Error::Stale));
}

#[test]
fn freed_with_the_last_handle() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let third = bench.launch(Slot::Repl);
    let id = bench.sealed(creator, &[1; 2000]);
    let theirs = bench.share(id, peer);
    // Any holder may grant.
    let last = bench.share(theirs, third);
    assert_eq!(bench.close(id), Ok(()));
    assert_eq!(bench.close(id), Err(Error::Stale));
    bench.kill(peer);
    assert_eq!(bench.used(), 2);
    assert_eq!(bench.close(last), Ok(()));
    assert_eq!(bench.used(), 0);
    assert_eq!(bench.buffers.buffers.iter().count(), 0);
    assert_eq!(bench.buffers.holds.iter().count(), 0);
}

#[test]
fn a_grant_ends_with_either_side() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let id = bench.sealed(creator, &[1]);
    let handle = bench.buffers.grant(id, peer).unwrap();
    bench.kill(peer);
    let next = bench.launch(WK);
    assert_eq!(bench.buffers.accept(next, &handle), Err(Error::Stale));
    assert_eq!(bench.buffers.grant(id, peer), Err(Error::PeerGone));

    // The granter closed its own handle, so the grant keeps the buffer.
    let handle = bench.buffers.grant(id, next).unwrap();
    bench.close(id).unwrap();
    assert_eq!(bench.used(), 1);
    bench.kill(creator);
    assert_eq!(bench.used(), 0);
    assert_eq!(bench.buffers.accept(next, &handle), Err(Error::Stale));
}

#[test]
fn only_a_grant_that_waits_can_be_withdrawn_and_only_by_its_granter() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let id = bench.sealed(creator, &[1]);
    let handle = bench.buffers.grant(id, peer).unwrap();
    assert_eq!(bench.withdraw(peer, &handle), Err(Error::Stale));
    bench.close(id).unwrap();
    assert_eq!(bench.withdraw(creator, &handle), Ok(()));
    assert_eq!(bench.used(), 0);
    assert_eq!(bench.withdraw(creator, &handle), Err(Error::Stale));
    assert_eq!(bench.buffers.accept(peer, &handle), Err(Error::Stale));

    let id = bench.sealed(creator, &[1]);
    let handle = bench.buffers.grant(id, peer).unwrap();
    let theirs = bench.buffers.accept(peer, &handle).unwrap();
    assert_eq!(bench.withdraw(creator, &handle), Err(Error::Busy));
    // The creator's own handle was never a grant.
    let own = id.key.to_handle(HANDLE_KIND);
    assert_eq!(bench.withdraw(creator, &own), Err(Error::Stale));
    assert_eq!(bench.close(theirs), Ok(()));
    assert_eq!(bench.withdraw(creator, &handle), Err(Error::Stale));
}

#[test]
fn limits_of_handles() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    let id = bench.sealed(creator, &[1]);
    let mine: Vec<BufferId> = (0..BUFFER_HANDLES)
        .map(|_| bench.create(peer, 1).unwrap())
        .collect();
    assert_eq!(bench.create(peer, 1), Err(Error::Limit));
    let handle = bench.buffers.grant(id, peer).unwrap();
    assert_eq!(bench.buffers.accept(peer, &handle), Err(Error::Limit));
    bench.close(mine[0]).unwrap();
    assert!(bench.buffers.accept(peer, &handle).is_ok());
    // Grants count for the one who makes them until they are accepted.
    for _ in 1..BUFFER_HANDLES {
        bench.buffers.grant(id, peer).unwrap();
    }
    assert_eq!(bench.buffers.grant(id, peer), Err(Error::Limit));
    assert_eq!(bench.create(creator, 1), Err(Error::Limit));
}

#[test]
fn limits_of_bytes_and_the_count_of_a_dead_creator() {
    let mut memory = memory();
    let mut bench = Bench::new(&mut memory);
    let creator = bench.launch(FG);
    let peer = bench.launch(WK);
    for size in [0, BUFFER_PER_PROCESS + 1, usize::MAX] {
        assert_eq!(bench.create(creator, size), Err(Error::Invalid));
    }
    let id = bench.create(creator, BUFFER_PER_PROCESS).unwrap();
    assert_eq!(bench.create(creator, 1), Err(Error::Limit));
    bench.buffers.seal(id).unwrap();
    let kept = bench.share(id, peer);
    bench.kill(creator);
    // The reader still holds it. A new process in the slot starts from
    // nothing, and the total still counts it.
    let next = bench.launch(FG);
    assert!(bench.create(next, BUFFER_PER_PROCESS).is_ok());
    let third = bench.launch(Slot::Repl);
    assert_eq!(bench.create(third, 1), Err(Error::Busy));
    bench.close(kept).unwrap();
    assert!(bench.create(third, 1).is_ok());
    bench.kill(next);
    bench.kill(third);
    bench.kill(peer);
    assert_eq!(bench.used(), 0);
}
