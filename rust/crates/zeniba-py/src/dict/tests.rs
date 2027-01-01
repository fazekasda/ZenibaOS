extern crate std;

use std::vec::Vec;

use super::*;
use crate::heap::{Heap, Progress};
use crate::names;
use crate::string::{new_bytes, new_str};

fn collect(heap: &mut Heap<'_>, roots: &[Value]) {
    heap.gc_start().unwrap();
    for &root in roots {
        heap.mark_root(root).unwrap();
    }
    while heap.gc_step(1, |_| {}).unwrap() != Progress::Done {}
}

fn int(n: usize) -> Value {
    Value::int(n as i32).unwrap()
}

fn contents(heap: &Heap<'_>, dict: Value) -> Vec<(Value, Value)> {
    let mut all = Vec::new();
    let mut position = 0;
    while let Some((next, key, value)) = next_entry(heap, dict, position).unwrap() {
        position = next;
        all.push((key, value));
    }
    all
}

/// Xorshift.
fn next(seed: &mut u32) -> usize {
    *seed ^= *seed << 13;
    *seed ^= *seed >> 17;
    *seed ^= *seed << 5;
    *seed as usize
}

#[test]
fn random_operations_match_a_model() {
    let mut words = std::vec![0; 64 * 1024];
    let mut heap = Heap::new(&mut words).unwrap();
    let dict = new_dict(&mut heap).unwrap();
    // Keys of several kinds, kept alive as roots whether stored or not.
    let mut keys = std::vec![Value::NONE, names::APPEND, names::EMPTY, int(0)];
    for n in 0..100 {
        keys.push(int(n + 1));
        let text = std::format!("k{n}").into_bytes();
        keys.push(new_str(&mut heap, &text).unwrap().unwrap());
        keys.push(new_bytes(&mut heap, &text).unwrap());
    }
    let mut model: Vec<(Value, Value)> = Vec::new();
    let mut seed = 3;
    for round in 0..20_000 {
        // Phases of growth and of shrinking.
        let adding = (round / 2000) % 2 == 0;
        let key = keys[next(&mut seed) % keys.len()];
        let at = model.iter().position(|&(known, _)| known == key);
        if (next(&mut seed) % 4 != 0) == adding {
            set(&mut heap, dict, key, int(round)).unwrap();
            match at {
                Some(at) => model[at].1 = int(round),
                None => model.push((key, int(round))),
            }
        } else {
            assert_eq!(delete(&mut heap, dict, key), Ok(at.is_some()));
            if let Some(at) = at {
                model.remove(at);
            }
        }
        if next(&mut seed) % 4000 == 0 {
            clear(&mut heap, dict).unwrap();
            model.clear();
        }
        assert_eq!(len(&heap, dict), Ok(model.len()));
        assert_eq!(
            get(&heap, dict, key).unwrap(),
            model.iter().find(|e| e.0 == key).map(|e| e.1)
        );
        if round % 501 == 0 {
            let mut roots = keys.clone();
            roots.push(dict);
            collect(&mut heap, &roots);
            assert_eq!(contents(&heap, dict), model);
        }
    }
}

#[test]
fn equal_keys_of_different_forms_are_one_key() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let dict = new_dict(&mut heap).unwrap();
    let plain = new_str(&mut heap, b"append").unwrap().unwrap();
    let bytes = new_bytes(&mut heap, b"append").unwrap();
    set(&mut heap, dict, names::APPEND, int(1)).unwrap();
    assert_eq!(get(&heap, dict, plain), Ok(Some(int(1))));
    assert_eq!(get(&heap, dict, bytes), Ok(None));
    set(&mut heap, dict, int(1), int(2)).unwrap();
    set(&mut heap, dict, Value::TRUE, int(3)).unwrap();
    assert_eq!(len(&heap, dict), Ok(2));
    assert_eq!(contents(&heap, dict)[1], (int(1), int(3)));
}

#[test]
fn a_large_dictionary_grows_in_steps_with_collections_between_them() {
    let mut words = std::vec![0; 256 * 1024];
    let mut heap = Heap::new(&mut words).unwrap();
    let dict = new_dict(&mut heap).unwrap();
    let mut most_steps = 0;
    for n in 0..10_000 {
        let mut steps = 1;
        while !set_step(&mut heap, dict, int(n), int(n)).unwrap() {
            steps += 1;
            if steps % 50 == 0 {
                collect(&mut heap, &[dict]);
            }
        }
        most_steps = most_steps.max(steps);
    }
    assert!(most_steps > 100);
    for n in 0..10_000 {
        assert_eq!(get(&heap, dict, int(n)), Ok(Some(int(n))));
    }
}

#[test]
fn a_store_during_a_rebuild_finishes_it() {
    let mut words = std::vec![0; 32 * 1024];
    let mut heap = Heap::new(&mut words).unwrap();
    let dict = new_dict(&mut heap).unwrap();
    let mut n = 0;
    while set_step(&mut heap, dict, int(n), int(n)).unwrap() {
        n += 1;
    }
    // Another writer comes while the rebuild is under way.
    set(&mut heap, dict, int(0), int(99)).unwrap();
    assert_eq!(set_step(&mut heap, dict, int(n), int(n)), Ok(true));
    assert_eq!(len(&heap, dict), Ok(n + 1));
    assert_eq!(get(&heap, dict, int(0)), Ok(Some(int(99))));
}

#[test]
fn a_full_arena_leaves_the_dictionary_as_it_was() {
    let mut words = [0; 1100];
    let mut heap = Heap::new(&mut words).unwrap();
    let dict = new_dict(&mut heap).unwrap();
    let mut n = 0;
    let fault = loop {
        match set_step(&mut heap, dict, int(n), int(n)) {
            Ok(true) => n += 1,
            Ok(false) => {}
            Err(fault) => break fault,
        }
    };
    assert_eq!(fault, Fault::NoSpace);
    assert_eq!(contents(&heap, dict).len(), n);
    assert_eq!(get(&heap, dict, int(n - 1)), Ok(Some(int(n - 1))));
}

#[test]
fn a_dictionary_that_changes_while_iterated_ends() {
    let mut words = std::vec![0; 16 * 1024];
    let mut heap = Heap::new(&mut words).unwrap();
    let dict = new_dict(&mut heap).unwrap();
    for n in 0..20 {
        set(&mut heap, dict, int(n), int(n)).unwrap();
    }
    let mut position = 0;
    let mut visits = 0;
    while let Some((next, key, value)) = next_entry(&heap, dict, position).unwrap() {
        position = next;
        delete(&mut heap, dict, key).unwrap();
        set(&mut heap, dict, key, value).unwrap();
        visits += 1;
        assert!(visits < 1000);
    }
    assert_eq!(len(&heap, dict), Ok(20));
}

/// Runs a search to its end, with `equal` in the place of `__eq__`.
fn search(
    heap: &mut Heap<'_>,
    dict: Value,
    key: Value,
    hash: u32,
    mut equal: impl FnMut(&mut Heap<'_>, usize) -> bool,
) -> Probe {
    let mut search = Search::new(hash);
    let mut probe = search.next(heap, dict, key).unwrap();
    loop {
        // A frame keeps the search in its slots between two steps.
        search = Search::load(&search.save()).unwrap();
        probe = match probe {
            Probe::Compare(entry) => {
                let answer = equal(heap, entry);
                search.answer(heap, dict, key, answer).unwrap()
            }
            Probe::More => search.next(heap, dict, key).unwrap(),
            end => return end,
        };
    }
}

#[test]
fn keys_that_python_compares() {
    let mut words = std::vec![0; 32 * 1024];
    let mut heap = Heap::new(&mut words).unwrap();
    let dict = new_dict(&mut heap).unwrap();
    // Cells stand for instances; they all have one hash.
    let mut objects = Vec::new();
    for n in 0..200 {
        let object = heap.alloc(Kind::Cell, 1).unwrap();
        assert_eq!(
            search(&mut heap, dict, object, 5, |_, _| false),
            Probe::Absent
        );
        while !reserve_step(&mut heap, dict).unwrap() {}
        assert_eq!(insert_new(&mut heap, dict, object, 5, int(n)), Ok(true));
        objects.push(object);
    }
    let probe = heap.alloc(Kind::Cell, 1).unwrap();
    let wanted = objects[150];
    let found = search(&mut heap, dict, probe, 5, |heap, entry| {
        entry_at(heap, dict, entry).unwrap().0 == wanted
    });
    let Probe::Found(entry) = found else {
        panic!("{found:?}");
    };
    assert_eq!(entry_at(&heap, dict, entry), Ok((wanted, int(150))));
    remove(&mut heap, dict, entry).unwrap();
    assert_eq!(
        search(&mut heap, dict, wanted, 5, |_, _| false),
        Probe::Absent
    );
    // An `__eq__` that changes the keys every time does not go on for ever.
    let mut calls = 0;
    let changed = search(&mut heap, dict, probe, 5, |heap, _| {
        calls += 1;
        set(heap, dict, int(calls), Value::NONE).unwrap();
        false
    });
    assert_eq!(changed, Probe::Changed);
    assert!(calls < 20);
}

/// A dictionary of `int(n)` to `int(n)` that is in the middle of a rebuild,
/// and its number of keys.
fn rebuilding(heap: &mut Heap<'_>) -> (Value, usize) {
    let dict = new_dict(heap).unwrap();
    let mut n = 0;
    // `set` finishes the rebuilds on the way, which take several steps.
    while n < 1000 {
        set(heap, dict, int(n), int(n)).unwrap();
        n += 1;
    }
    while set_step(heap, dict, int(n), int(n)).unwrap() {
        n += 1;
    }
    assert_ne!(field(heap, dict, PHASE), Ok(IDLE));
    (dict, n)
}

#[test]
fn reads_delete_and_clear_during_a_rebuild() {
    let mut words = std::vec![0; 64 * 1024];
    let mut heap = Heap::new(&mut words).unwrap();
    let (dict, n) = rebuilding(&mut heap);
    assert_eq!(get(&heap, dict, int(7)), Ok(Some(int(7))));
    assert_eq!(get(&heap, dict, int(n)), Ok(None));
    assert_eq!(contents(&heap, dict).len(), n);
    assert_eq!(delete(&mut heap, dict, int(7)), Ok(true));
    assert_eq!(field(&heap, dict, PHASE), Ok(IDLE));
    assert_eq!(get(&heap, dict, int(7)), Ok(None));
    assert_eq!(len(&heap, dict), Ok(n - 1));

    let (dict, _) = rebuilding(&mut heap);
    clear(&mut heap, dict).unwrap();
    assert_eq!(field(&heap, dict, PHASE), Ok(IDLE));
    assert_eq!(len(&heap, dict), Ok(0));
    assert!(contents(&heap, dict).is_empty());
    set(&mut heap, dict, int(1), int(2)).unwrap();
    assert_eq!(get(&heap, dict, int(1)), Ok(Some(int(2))));
}

#[test]
fn a_search_that_starts_during_a_rebuild() {
    let mut words = std::vec![0; 64 * 1024];
    let mut heap = Heap::new(&mut words).unwrap();
    let (dict, n) = rebuilding(&mut heap);
    let key = int(7);
    let hash = direct_hash(&heap, key).unwrap().unwrap();
    let Probe::Found(entry) = search(&mut heap, dict, key, hash, |_, _| false) else {
        panic!("the key is stored");
    };
    assert_eq!(field(&heap, dict, PHASE), Ok(IDLE));
    assert_eq!(entry_at(&heap, dict, entry), Ok((key, key)));
    assert_eq!(len(&heap, dict), Ok(n));
}

#[test]
fn a_store_succeeds_after_no_space_and_a_collection() {
    let mut words = [0; 1400];
    let mut heap = Heap::new(&mut words).unwrap();
    let dict = new_dict(&mut heap).unwrap();
    // Garbage that only a collection gets back.
    let held = heap.alloc(Kind::Raw, 600).unwrap();
    let mut n = 0;
    loop {
        match set_step(&mut heap, dict, int(n), int(n)) {
            Ok(true) => n += 1,
            Ok(false) => {}
            Err(fault) => {
                assert_eq!(fault, Fault::NoSpace);
                break;
            }
        }
    }
    collect(&mut heap, &[dict]);
    assert_eq!(heap.kind(held), Err(Fault::Corrupt));
    while !set_step(&mut heap, dict, int(n), int(n)).unwrap() {}
    assert_eq!(len(&heap, dict), Ok(n + 1));
    for m in 0..=n {
        assert_eq!(get(&heap, dict, int(m)), Ok(Some(int(m))));
    }
}

#[test]
fn a_dictionary_keeps_its_keys_and_values_alive() {
    let mut words = [0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let dict = new_dict(&mut heap).unwrap();
    let key = new_str(&mut heap, b"key").unwrap().unwrap();
    let value = new_str(&mut heap, b"value").unwrap().unwrap();
    set(&mut heap, dict, key, value).unwrap();
    let garbage = new_str(&mut heap, b"garbage").unwrap().unwrap();
    collect(&mut heap, &[dict]);
    assert_eq!(heap.kind(garbage), Err(Fault::Corrupt));
    assert_eq!(heap.bytes(key), Ok(&b"key"[..]));
    assert_eq!(heap.bytes(value), Ok(&b"value"[..]));
    assert_eq!(get(&heap, dict, key), Ok(Some(value)));
}

/// `count` names whose places in an index all begin at the first slot, or
/// spread over it.
fn names_in(heap: &mut Heap<'_>, count: usize, one_place: bool) -> Vec<Value> {
    let mut names = Vec::new();
    for n in 0u32.. {
        let text = std::format!("k{n}");
        let hash = crate::string::hash_bytes(text.as_bytes());
        if one_place && home_slot(hash, 256) != 0 {
            continue;
        }
        names.push(new_str(heap, text.as_bytes()).unwrap().unwrap());
        if names.len() == count {
            break;
        }
    }
    names
}

/// What a copy and a rebuild read, of 64 names that collide or do not.
#[test]
fn colliding_names_are_counted_by_a_copy_and_a_rebuild() {
    let mut words = std::vec![0; 1 << 16];
    let heap = &mut Heap::new(&mut words).unwrap();
    let mut counts = Vec::new();
    for one_place in [false, true] {
        let dict = new_dict(heap).unwrap();
        for name in names_in(heap, 64, one_place) {
            set(heap, dict, name, Value::TRUE).unwrap();
        }
        heap.take_read(1);
        copy(heap, dict).unwrap();
        let copied = heap.take_read(1);
        while used(heap, dict).unwrap() < 64 || field(heap, dict, PHASE).unwrap() != IDLE {
            reserve_step(heap, dict).unwrap();
        }
        heap.take_read(1);
        begin(heap, dict).unwrap();
        while !reserve_step(heap, dict).unwrap() {}
        counts.push((copied, heap.take_read(1)));
    }
    let [(spread_copy, spread_rebuild), (copy, rebuild)] = counts[..] else {
        panic!("two dictionaries");
    };
    // The n-th of 64 names in one run reads n places.
    assert!(rebuild > 6_000 && copy > 6_000, "{copy} {rebuild}");
    assert!(
        spread_copy < copy / 8 && spread_rebuild < rebuild / 8,
        "{spread_copy} {spread_rebuild}"
    );
}

/// A comparison with a long name of an equal hash reads its bytes.
#[test]
fn the_bytes_of_a_compared_name_are_counted() {
    let mut words = std::vec![0; 1 << 14];
    let heap = &mut Heap::new(&mut words).unwrap();
    let dict = new_dict(heap).unwrap();
    let text = [b'x'; 255];
    let stored = new_str(heap, &text).unwrap().unwrap();
    let sought = new_str(heap, &text).unwrap().unwrap();
    set(heap, dict, stored, Value::TRUE).unwrap();
    heap.take_read(1);
    assert_eq!(get(heap, dict, sought), Ok(Some(Value::TRUE)));
    assert_eq!(heap.take_read(1), PLACE_WORDS + 255 / 4 - FREE_WORDS);
}

/// A long name that is sought among integers of its hash reads none of its
/// bytes, so they are not counted for each of them.
#[test]
fn a_long_name_among_integers_of_its_hash_is_not_counted() {
    let mut words = std::vec![0; 1 << 14];
    let heap = &mut Heap::new(&mut words).unwrap();
    let dict = new_dict(heap).unwrap();
    let text = std::vec![b'x'; 4096];
    let hash = crate::string::hash_bytes(&text);
    let sought = new_str(heap, &text).unwrap().unwrap();
    let same = Value::int(hash.cast_signed()).unwrap();
    assert_eq!(direct_hash(heap, same), Ok(Some(hash)));
    set(heap, dict, same, Value::TRUE).unwrap();
    heap.take_read(1);
    assert_eq!(get(heap, dict, sought), Ok(None));
    assert_eq!(heap.take_read(1), 0);
}

#[test]
fn a_bounded_look_up_stops_among_deleted_entries() {
    let mut words = std::vec![0; 128 * 1024];
    let mut heap = Heap::new(&mut words).unwrap();
    let dict = new_dict(&mut heap).unwrap();
    for n in 0..4097 {
        set(&mut heap, dict, int(n), int(n)).unwrap();
    }
    for n in 0..4096 {
        assert!(delete(&mut heap, dict, int(n)).unwrap());
    }
    let mut position = 0;
    let mut looked = 0;
    let found = loop {
        let (stretch, read) = next_entry_within(&heap, dict, position, 64).unwrap();
        assert!(read <= 64 * ENTRY_WORDS, "{read}");
        looked += read;
        match stretch {
            Stretch::More(next) => position = next,
            other => break other,
        }
    };
    assert!(matches!(found, Stretch::Entry(_, key, _) if key == int(4096)));
    assert_eq!(looked, 4097 * ENTRY_WORDS);
}
