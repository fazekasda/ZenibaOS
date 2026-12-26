extern crate std;

use std::vec;

use super::*;
use crate::{Generations, Slot};

#[test]
fn a_block_of_scattered_pages_reads_as_one_range() {
    let mut memory = vec![0; 4 * PAGE + 7];
    let mut generations = Generations::new();
    let process = generations.issue(Slot::Foreground);
    let mut pool = Pool::new(&mut memory);
    let [a, b, c] = [0, 1, 2].map(|_| pool.allocate(process, Kind::Stream, 1).unwrap());
    assert_eq!(pool.write(&b, 0, &[7; PAGE]), PAGE);
    pool.free(a);
    pool.free(c);

    // Three pages are free, of which two lie apart.
    assert_eq!(
        pool.allocate(process, Kind::Stream, 3 * PAGE + 1).err(),
        Some(Error::Busy)
    );
    let d = pool.allocate(process, Kind::Stream, 3 * PAGE).unwrap();
    assert_eq!(d.size(), 3 * PAGE);
    assert_eq!(pool.used_pages(), (4, 4, 0));
    let mut bytes = [0; 3 * PAGE];
    for (at, byte) in bytes.iter_mut().enumerate() {
        *byte = (at % 251) as u8;
    }
    assert_eq!(pool.write(&d, 0, &bytes), bytes.len());
    let mut into = [0; 3 * PAGE];
    assert_eq!(pool.read(&d, 0, &mut into), into.len());
    assert_eq!(into, bytes);

    let mut four = [0; 4];
    assert_eq!(pool.read(&d, PAGE - 2, &mut four), 4);
    assert_eq!(four, bytes[PAGE - 2..PAGE + 2]);
    assert_eq!(pool.write(&d, 3 * PAGE - 2, &[1, 2, 3, 4]), 2);
    assert_eq!(pool.read(&d, 3 * PAGE - 2, &mut four), 2);
    assert_eq!(four[..2], [1, 2]);
    assert_eq!(pool.read(&d, 3 * PAGE, &mut four), 0);
    assert_eq!(pool.read(&d, usize::MAX, &mut four), 0);

    let mut other = [0; PAGE];
    assert_eq!(pool.read(&b, 0, &mut other), PAGE);
    assert_eq!(other, [7; PAGE]);
    pool.free(d);
    pool.free(b);
    assert_eq!(pool.used_pages(), (0, 0, 0));
    let all = pool.allocate(process, Kind::Stream, 4 * PAGE).unwrap();
    assert_eq!(pool.write(&all, 0, &[9; 4 * PAGE]), 4 * PAGE);
    pool.free(all);
}

#[test]
fn each_kind_has_its_limits() {
    let mut memory = vec![0; POOL];
    let mut generations = Generations::new();
    let first = generations.issue(Slot::Foreground);
    let second = generations.issue(Slot::Background0);
    let third = generations.issue(Slot::Repl);
    let mut pool = Pool::new(&mut memory);
    for bytes in [0, BUFFER_PER_PROCESS + 1, usize::MAX] {
        let got = pool.allocate(first, Kind::Buffer, bytes);
        assert_eq!(got.err(), Some(Error::Invalid));
    }
    let got = pool.allocate(first, Kind::Stream, STREAM_TOTAL + 1);
    assert_eq!(got.err(), Some(Error::Invalid));

    let large = pool
        .allocate(first, Kind::Buffer, BUFFER_PER_PROCESS)
        .unwrap();
    let got = pool.allocate(first, Kind::Buffer, 1);
    assert_eq!(got.err(), Some(Error::Limit));
    let other = pool
        .allocate(second, Kind::Buffer, BUFFER_PER_PROCESS)
        .unwrap();
    let got = pool.allocate(third, Kind::Buffer, 1);
    assert_eq!(got.err(), Some(Error::Busy));
    let stream = pool.allocate(third, Kind::Stream, STREAM_TOTAL).unwrap();
    let got = pool.allocate(third, Kind::Stream, 1);
    assert_eq!(got.err(), Some(Error::Busy));
    assert_eq!(pool.used_pages(), (704, 192, 512));

    // A later process in the slot starts at nothing, and the old block that
    // it outlives does not count for it.
    let later = generations.issue(Slot::Foreground);
    let got = pool.allocate(later, Kind::Buffer, 1);
    assert_eq!(got.err(), Some(Error::Busy));
    pool.free(other);
    let small = pool.allocate(later, Kind::Buffer, 1).unwrap();
    pool.free(large);
    let rest = BUFFER_PER_PROCESS - PAGE;
    let filled = pool.allocate(later, Kind::Buffer, rest).unwrap();
    let got = pool.allocate(later, Kind::Buffer, 1);
    assert_eq!(got.err(), Some(Error::Limit));
    pool.free(small);
    pool.free(filled);
    pool.free(stream);
    assert_eq!(pool.used_pages(), (0, 0, 0));
}
