use super::*;

const WORDS: usize = 8192;

/// Xorshift: enough to vary the graphs, and the same on every run.
struct Rng(u32);

impl Rng {
    fn below(&mut self, limit: usize) -> usize {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 17;
        self.0 ^= self.0 << 5;
        self.0 as usize % limit
    }
}

fn collect(heap: &mut Heap<'_>, roots: &[Value], fuel: u32) -> usize {
    collect_counting(heap, roots, fuel, |_| {})
}

/// Returns the number of steps.
fn collect_counting(
    heap: &mut Heap<'_>,
    roots: &[Value],
    fuel: u32,
    mut dead: impl FnMut(&[u32]),
) -> usize {
    heap.gc_start().unwrap();
    for &root in roots {
        heap.mark_root(root).unwrap();
    }
    let mut steps = 1;
    while heap.gc_step(fuel, &mut dead).unwrap() != Progress::Done {
        steps += 1;
    }
    steps
}

/// Walks all blocks: they fill the arena, the bitmap names exactly their
/// starts, and the figures agree with them.
fn check(heap: &Heap<'_>) {
    let mut offset = heap.first;
    let mut free = 0;
    while (offset as usize) < heap.words.len() {
        assert!(heap.is_start(offset));
        let header = Header(heap.words[offset as usize]);
        assert!(header.size() > 0);
        assert_eq!(heap.words[offset as usize] & MARK, 0);
        if header.kind() == Some(Kind::Free) {
            free += header.size();
        }
        for inside in offset + 1..offset + header.size() {
            assert!(!heap.is_start(inside));
        }
        offset += header.size();
    }
    assert_eq!(offset as usize, heap.words.len());
    assert_eq!(free, heap.stats().free);
}

#[test]
fn refuses_arenas_outside_the_limits() {
    let mut small = [0; MIN_WORDS - 1];
    assert_eq!(Heap::new(&mut small).err(), Some(ArenaError::TooSmall));
    let mut least = [u32::MAX; MIN_WORDS];
    check(&Heap::new(&mut least).unwrap());
}

#[test]
fn random_graphs_match_a_model() {
    const NODES: usize = 64;
    const EDGES: usize = 4;
    for seed in 1..50 {
        let mut rng = Rng(seed);
        let mut words = [u32::MAX; WORDS];
        let mut heap = Heap::new(&mut words).unwrap();
        let mut nodes = [Value::NULL; NODES];
        let mut edges = [[None; EDGES]; NODES];
        for node in &mut nodes {
            *node = heap.alloc(Kind::Values, EDGES + 1).unwrap();
            // Garbage between the nodes.
            heap.alloc(Kind::Raw, rng.below(8)).unwrap();
        }
        for (i, (&node, node_edges)) in nodes.iter().zip(&mut edges).enumerate() {
            let mut values = heap.values_mut(node).unwrap();
            assert!(values.set(EDGES, Value::int(i as i32).unwrap()));
            for (slot, edge) in node_edges.iter_mut().enumerate() {
                if rng.below(3) == 0 {
                    let to = rng.below(NODES);
                    *edge = Some(to);
                    assert!(values.set(slot, nodes[to]));
                }
            }
        }
        let mut live = [false; NODES];
        let mut roots = [Value::NONE; 3];
        for root in &mut roots {
            let node = rng.below(NODES);
            live[node] = true;
            *root = nodes[node];
        }
        for _ in 0..NODES {
            for from in 0..NODES {
                if live[from] {
                    for &to in edges[from].iter().flatten() {
                        live[to] = true;
                    }
                }
            }
        }
        collect(&mut heap, &roots, 1 + rng.below(4) as u32);
        check(&heap);
        let count = live.iter().filter(|&&live| live).count() as u32;
        assert_eq!(heap.stats().used, count * (HEADER_WORDS + EDGES as u32 + 1));
        for (i, &node) in nodes.iter().enumerate() {
            if !live[i] {
                assert_eq!(heap.kind(node), Err(Fault::Corrupt));
                continue;
            }
            let values = heap.values(node).unwrap();
            assert_eq!(values.get(EDGES), Value::int(i as i32));
            for (slot, edge) in edges[i].iter().enumerate() {
                let expected = edge.map_or(Value::NULL, |to| nodes[to]);
                assert_eq!(values.get(slot), Some(expected));
            }
        }
    }
}

#[test]
fn exhaustion_is_no_space_and_the_heap_goes_on() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let empty = heap.stats();
    let mut count = 0;
    while heap.alloc(Kind::Raw, 30).is_ok() {
        count += 1;
    }
    assert!(count > 0);
    assert_eq!(heap.alloc(Kind::Raw, 30), Err(Fault::NoSpace));
    assert_eq!(heap.alloc(Kind::Raw, usize::MAX), Err(Fault::NoSpace));
    assert_eq!(
        heap.alloc_bytes_uninit(Kind::Str, usize::MAX),
        Err(Fault::NoSpace)
    );
    collect(&mut heap, &[], 8);
    check(&heap);
    assert_eq!(heap.stats().free, empty.free);
    assert_eq!(heap.stats().largest_free, empty.largest_free);
    assert_eq!(heap.stats().collections, 1);
    // All of the arena in one block.
    heap.alloc(Kind::Raw, (empty.free - HEADER_WORDS) as usize)
        .unwrap();
    assert_eq!(heap.stats().free, 0);
}

#[test]
fn freed_neighbours_merge_in_the_sweep() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let mut blocks = [Value::NULL; 64];
    let mut n = 0;
    while n < blocks.len() {
        let Ok(block) = heap.alloc(Kind::Raw, 20) else {
            break;
        };
        blocks[n] = block;
        n += 1;
    }
    let large = heap.stats().largest_free + 100;
    for &block in blocks[..n].iter().step_by(2) {
        heap.free(block).unwrap();
        assert_eq!(heap.free(block), Err(Fault::Corrupt));
    }
    check(&heap);
    assert_eq!(heap.alloc(Kind::Raw, large as usize), Err(Fault::NoSpace));
    for &block in blocks[..n].iter().skip(1).step_by(2) {
        heap.free(block).unwrap();
    }
    collect(&mut heap, &[], 8);
    check(&heap);
    heap.alloc(Kind::Raw, large as usize).unwrap();
}

#[test]
fn shrinking_gives_back_the_end_even_one_word() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let block = heap.alloc(Kind::Tuple, 10).unwrap();
    let after = heap.alloc(Kind::Cell, 1).unwrap();
    let used = heap.stats().used;
    heap.shrink(block, 9).unwrap();
    check(&heap);
    heap.shrink(block, 2).unwrap();
    check(&heap);
    assert_eq!(heap.values(block).unwrap().len(), 2);
    assert_eq!(heap.stats().used, used - 8);
    assert_eq!(heap.shrink(block, 3), Err(Fault::Corrupt));

    let text = heap.alloc_bytes_uninit(Kind::Str, 11).unwrap();
    heap.bytes_mut(text)
        .unwrap()
        .copy_from_slice(b"hello world");
    heap.shrink_bytes(text, 5).unwrap();
    assert_eq!(heap.bytes(text), Ok(&b"hello"[..]));
    collect(&mut heap, &[block, after, text], 1);
    check(&heap);
    assert_eq!(heap.bytes(text), Ok(&b"hello"[..]));
}

#[test]
fn a_long_list_survives_linked_either_way() {
    let mut words = [0; WORDS];
    for forwards in [true, false] {
        let mut heap = Heap::new(&mut words).unwrap();
        let mut head = Value::NONE;
        let mut tail = Value::NONE;
        const LENGTH: usize = 1500;
        for _ in 0..LENGTH {
            let node = heap.alloc(Kind::Cell, 1).unwrap();
            if forwards {
                assert!(heap.values_mut(node).unwrap().set(0, head));
                head = node;
            } else if head == Value::NONE {
                head = node;
                tail = node;
                assert!(heap.values_mut(node).unwrap().set(0, Value::NONE));
            } else {
                assert!(heap.values_mut(node).unwrap().set(0, Value::NONE));
                assert!(heap.values_mut(tail).unwrap().set(0, node));
                tail = node;
            }
        }
        assert!(collect(&mut heap, &[head], 1) > 100);
        check(&heap);
        let mut length = 0;
        let mut next = head;
        while next != Value::NONE {
            next = heap.values(next).unwrap().get(0).unwrap();
            length += 1;
        }
        assert_eq!(length, LENGTH);
    }
}

#[test]
fn cycles_are_kept_while_reachable_and_then_freed() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let empty = heap.stats().free;
    let a = heap.alloc(Kind::Values, 2).unwrap();
    let b = heap.alloc(Kind::Values, 2).unwrap();
    for (node, other) in [(a, b), (b, a)] {
        let mut values = heap.values_mut(node).unwrap();
        assert!(values.set(0, other));
        assert!(values.set(1, node));
    }
    collect(&mut heap, &[a], 1);
    assert_eq!(heap.kind(b), Ok(Kind::Values));
    collect(&mut heap, &[], 1);
    assert_eq!(heap.stats().free, empty);
}

#[test]
fn a_huge_block_is_scanned_in_pieces() {
    let mut words = [u32::MAX; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let leaf = heap.alloc(Kind::Float, 1).unwrap();
    let huge = heap.alloc(Kind::Values, 4000).unwrap();
    assert!(heap.values_mut(huge).unwrap().set(3999, leaf));
    assert!(collect(&mut heap, &[huge], 1) >= 4000 / 16);
    check(&heap);
    assert_eq!(heap.kind(leaf), Ok(Kind::Float));
}

#[test]
fn a_block_filled_in_pieces_never_shows_garbage() {
    let mut words = [u32::MAX; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    for (kind, len) in [(Kind::Tuple, 100), (Kind::Values, 1)] {
        let block = heap.alloc_filling(kind, len).unwrap();
        assert_eq!(heap.kind(block), Ok(Kind::Filling));
        assert!(heap.values(block).is_err());
        assert!(heap.payload(block).is_err());
        let mut written = 0;
        while written < len {
            // Only the block itself keeps the value while others are made.
            let item = heap.alloc(Kind::Float, 1).unwrap();
            let done = heap.fill(block, &[item]).unwrap();
            written += 1;
            assert_eq!(done, written == len);
            collect(&mut heap, &[block], 2);
            check(&heap);
            assert_eq!(heap.kind(item), Ok(Kind::Float));
        }
        assert_eq!(heap.kind(block), Ok(kind));
        assert_eq!(heap.values(block).unwrap().len(), len);
        assert_eq!(heap.fill(block, &[Value::NONE]), Err(Fault::Corrupt));
    }
    let block = heap.alloc_filling(Kind::Values, 2).unwrap();
    assert_eq!(heap.fill(block, &[Value::NONE; 3]), Err(Fault::Corrupt));
}

#[test]
fn dead_handles_are_reported_once() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let mut handles = [Value::NULL; 3];
    for (i, handle) in handles.iter_mut().enumerate() {
        *handle = heap.alloc(Kind::Handle, 1).unwrap();
        heap.raw_mut(*handle).unwrap()[0] = i as u32;
    }
    let mut seen = [0; 3];
    collect_counting(&mut heap, &handles[1..2], 1, |h| seen[h[0] as usize] += 1);
    assert_eq!(seen, [1, 0, 1]);
    collect_counting(&mut heap, &[], 1, |h| seen[h[0] as usize] += 1);
    collect_counting(&mut heap, &[], 1, |h| seen[h[0] as usize] += 1);
    assert_eq!(seen, [1, 1, 1]);
}

#[test]
fn weak_references_can_be_dropped_after_marking() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let kept = heap.alloc_bytes_uninit(Kind::Str, 0).unwrap();
    let dropped = heap.alloc_bytes_uninit(Kind::Str, 0).unwrap();
    heap.gc_start().unwrap();
    heap.mark_root(kept).unwrap();
    assert!(heap.is_marked(kept).is_err());
    while heap.gc_step(1, |_| {}).unwrap() != Progress::Marked {}
    assert_eq!(heap.is_marked(kept), Ok(true));
    assert_eq!(heap.is_marked(dropped), Ok(false));
    assert_eq!(heap.alloc(Kind::Cell, 1), Err(Fault::Corrupt));
    assert_eq!(heap.free(kept), Err(Fault::Corrupt));
    while heap.gc_step(1, |_| {}).unwrap() != Progress::Done {}
    assert_eq!(heap.kind(dropped), Err(Fault::Corrupt));
}

#[test]
fn bad_references_are_noticed() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let block = heap.alloc(Kind::Raw, 8).unwrap();
    let Class::Ref(offset) = block.class() else {
        panic!("not a reference");
    };
    // A payload that looks like a header is still not a block.
    heap.raw_mut(block).unwrap()[0] = Header::new(2, Kind::Cell).0;
    for bad in [1, offset + 2, 2048, Value::OFFSET_MAX] {
        let bad = Value::reference(bad).unwrap();
        assert_eq!(heap.kind(bad), Err(Fault::Corrupt));
        heap.gc_start().unwrap();
        assert_eq!(heap.mark_root(bad), Err(Fault::Corrupt));
        while heap.gc_step(8, |_| {}).unwrap() != Progress::Done {}
        // The root that was refused kept nothing, so allocate again.
        assert_eq!(heap.kind(block), Err(Fault::Corrupt));
        let again = heap.alloc(Kind::Raw, 8).unwrap();
        assert_eq!(again, block);
        heap.raw_mut(block).unwrap()[0] = Header::new(2, Kind::Cell).0;
    }
    assert_eq!(heap.kind(Value::NONE), Err(Fault::Corrupt));
    assert_eq!(heap.values(block).map(|_| ()), Err(Fault::Corrupt));
}

#[test]
fn values_cannot_change_during_a_collection() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let filling = heap.alloc_filling(Kind::Tuple, 1).unwrap();
    let list = heap.alloc(Kind::Values, 2).unwrap();
    heap.gc_start().unwrap();
    for marked in [false, true] {
        if marked {
            while heap.gc_step(1, |_| {}).unwrap() != Progress::Marked {}
        } else {
            heap.mark_root(filling).unwrap();
            heap.mark_root(list).unwrap();
        }
        assert_eq!(heap.fill(filling, &[Value::NONE]), Err(Fault::Corrupt));
        assert!(heap.values_mut(list).is_err());
        assert_eq!(heap.copy_values(list, 0, list, 1, 1), Err(Fault::Corrupt));
        // The raw words stay writable, for weak tables.
        assert!(heap.raw_mut(list).is_ok());
    }
    while heap.gc_step(1, |_| {}).unwrap() != Progress::Done {}
    assert_eq!(heap.fill(filling, &[Value::NONE]), Ok(true));
    assert!(heap.values_mut(list).is_ok());
}

#[test]
fn raw_prefixes_are_not_traced() {
    let mut words = [0; 2048];
    for kind in [Kind::List, Kind::Dict] {
        let mut heap = Heap::new(&mut words).unwrap();
        // The raw words of a dict and one value.
        let owner = heap.alloc(kind, 7).unwrap();
        let kept = heap.alloc(Kind::Cell, 1).unwrap();
        let dropped = heap.alloc(Kind::Cell, 1).unwrap();
        // A number that happens to look like a reference keeps nothing.
        heap.raw_mut(owner).unwrap()[0] = dropped.bits();
        assert!(heap.values_mut(owner).unwrap().set(0, kept));
        collect(&mut heap, &[owner], 1);
        check(&heap);
        assert_eq!(heap.kind(kept), Ok(Kind::Cell));
        assert_eq!(heap.kind(dropped), Err(Fault::Corrupt));
        assert_eq!(heap.payload(owner).unwrap()[0], dropped.bits());
    }
}

#[test]
fn a_handle_is_reported_once_by_a_sweep_that_pauses() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let mut live = [Value::NULL; 40];
    for (i, block) in live.iter_mut().enumerate() {
        *block = heap.alloc(Kind::Raw, 1).unwrap();
        if i == 20 {
            heap.alloc(Kind::Handle, 1).unwrap();
        }
    }
    let mut reports = 0;
    let mut pauses = 0;
    heap.gc_start().unwrap();
    for &block in &live {
        heap.mark_root(block).unwrap();
    }
    loop {
        match heap.gc_step(1, |_| reports += 1).unwrap() {
            Progress::More => pauses += 1,
            Progress::Marked => {}
            Progress::Done => break,
        }
    }
    assert!(pauses > 5);
    assert_eq!(reports, 1);
    check(&heap);
}

#[test]
fn alloc_looks_at_the_first_block_of_its_own_class() {
    let mut words = [0; 4096];
    let mut heap = Heap::new(&mut words).unwrap();
    // Two blocks of the class from 992 to 1023 words, kept apart.
    let larger = heap.alloc(Kind::Raw, 998).unwrap();
    heap.alloc(Kind::Raw, 0).unwrap();
    let smaller = heap.alloc(Kind::Raw, 990).unwrap();
    heap.alloc(Kind::Raw, 0).unwrap();
    let rest = heap.stats().largest_free - HEADER_WORDS;
    heap.alloc(Kind::Raw, rest as usize).unwrap();
    heap.free(larger).unwrap();
    // The only free block fits and no higher class has one.
    assert_eq!(heap.alloc(Kind::Raw, 996), Ok(larger));
    heap.free(larger).unwrap();
    heap.free(smaller).unwrap();
    // The smaller block is first now and hides the larger one.
    assert_eq!(heap.alloc(Kind::Raw, 996), Err(Fault::NoSpace));
    check(&heap);
}

#[test]
fn copies_between_blocks_and_within_one() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let list = heap.alloc(Kind::Values, 5).unwrap();
    let other = heap.alloc(Kind::Tuple, 2).unwrap();
    for i in 0..4 {
        assert!(
            heap.values_mut(list)
                .unwrap()
                .set(i, Value::int(i as i32).unwrap())
        );
    }
    heap.copy_values(list, 0, list, 1, 4).unwrap();
    heap.copy_values(list, 3, other, 0, 2).unwrap();
    let ints = |values: Values<'_>| {
        let mut out = [0; 5];
        for (slot, value) in out.iter_mut().zip(values.iter()) {
            *slot = value.as_int().unwrap();
        }
        out
    };
    assert_eq!(ints(heap.values(list).unwrap()), [0, 0, 1, 2, 3]);
    assert_eq!(ints(heap.values(other).unwrap()), [2, 3, 0, 0, 0]);
    for (from, to, count) in [(4, 0, 2), (0, 4, 2), (1, 0, usize::MAX)] {
        assert_eq!(
            heap.copy_values(list, from, list, to, count),
            Err(Fault::Corrupt)
        );
    }

    let text = heap.alloc_bytes_uninit(Kind::Str, 7).unwrap();
    let start = heap.alloc_bytes_uninit(Kind::Bytes, 3).unwrap();
    heap.bytes_mut(text).unwrap().copy_from_slice(b"abcdefg");
    heap.copy_bytes(text, 0, text, 2, 5).unwrap();
    assert_eq!(heap.bytes(text), Ok(&b"ababcde"[..]));
    heap.copy_bytes(text, 4, start, 0, 3).unwrap();
    assert_eq!(heap.bytes(start), Ok(&b"cde"[..]));
    assert_eq!(heap.copy_bytes(text, 0, start, 1, 3), Err(Fault::Corrupt));
    assert_eq!(heap.copy_bytes(list, 0, start, 0, 1), Err(Fault::Corrupt));
    assert_eq!(heap.shrink_bytes(text, usize::MAX), Err(Fault::Corrupt));
    check(&heap);
}
