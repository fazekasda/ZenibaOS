extern crate std;

use std::vec::Vec;

use super::*;
use crate::heap::{Heap, Progress};
use crate::{Class, Fault, string};

const WORDS: usize = 32 * 1024;

#[test]
fn every_static_name_is_found_by_its_text() {
    for id in 1..NAME_COUNT as u32 {
        let value = Value::static_name(id).unwrap();
        assert_eq!(find_static(static_text(id).unwrap()), Some(value));
    }
    assert_eq!(static_text(0), None);
    assert_eq!(static_text(NAME_COUNT as u32), None);
    assert_eq!(find_static(b"no such name"), None);
    assert_eq!(APPEND.class(), Class::Name(Id::APPEND as u32));
    assert_eq!(find_static(b""), Some(EMPTY));
}

fn collect(heap: &mut Heap<'_>, names: &mut Names, roots: &[Value]) {
    heap.gc_start().unwrap();
    names.mark_roots(heap).unwrap();
    for &root in roots {
        heap.mark_root(root).unwrap();
    }
    loop {
        match heap.gc_step(1, |_| {}).unwrap() {
            Progress::More => {}
            Progress::Marked => while !names.sweep_step(heap, 1).unwrap() {},
            Progress::Done => return,
        }
    }
}

/// Xorshift.
fn next(seed: &mut u32) -> usize {
    *seed ^= *seed << 13;
    *seed ^= *seed >> 17;
    *seed ^= *seed << 5;
    *seed as usize
}

#[test]
fn names_match_a_model_with_collections_in_between() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let mut names = Names::new();
    let mut live: Vec<(Vec<u8>, Value)> = Vec::new();
    let mut seed = 7;
    for round in 0..4000 {
        let text = std::format!("n{}", next(&mut seed) % 600).into_bytes();
        let value = names.intern(&mut heap, &text).unwrap().unwrap();
        match live.iter().find(|(known, _)| *known == text) {
            Some(&(_, known)) => assert_eq!(known, value),
            None => {
                assert!(live.iter().all(|&(_, other)| other != value));
                live.push((text.clone(), value));
            }
        }
        assert_eq!(string::str_bytes(&heap, value), Ok(&text[..]));
        if next(&mut seed) % 4 == 0 {
            live.swap_remove(next(&mut seed) % live.len());
        }
        if round % 97 == 0 {
            let roots: Vec<Value> = live.iter().map(|&(_, value)| value).collect();
            collect(&mut heap, &mut names, &roots);
            assert_eq!(names.len(), live.len());
            for (text, value) in &live {
                assert_eq!(names.intern(&mut heap, text), Ok(Ok(*value)));
            }
        }
    }
}

#[test]
fn static_names_and_bad_text() {
    let mut words = std::vec![0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let mut names = Names::new();
    assert_eq!(names.intern(&mut heap, b"append"), Ok(Ok(APPEND)));
    assert_eq!(names.intern(&mut heap, &[0xff]), Ok(Err(NotUtf8)));
    assert!(names.is_empty());
}

#[test]
fn a_full_arena_leaves_the_table_as_it_was() {
    let mut words = std::vec![0; 1100];
    let mut heap = Heap::new(&mut words).unwrap();
    let mut names = Names::new();
    let mut kept = Vec::new();
    for n in 0.. {
        let text = std::format!("name {n}").into_bytes();
        match names.intern(&mut heap, &text) {
            Ok(Ok(value)) => kept.push((text, value)),
            other => {
                assert_eq!(other, Err(Fault::NoSpace));
                break;
            }
        }
    }
    assert_eq!(names.len(), kept.len());
    for (text, value) in &kept {
        assert_eq!(names.intern(&mut heap, text), Ok(Ok(*value)));
    }
}

#[test]
fn only_micropythons_numbers_are_names_of_a_mpy_file() {
    assert_eq!(mpy_name(0), None);
    assert_eq!(mpy_name(1), Some(EMPTY));
    assert_eq!(mpy_name(MPY_NAME_MAX), Some(ZIP));
    assert_eq!(mpy_name(MPY_NAME_MAX + 1), None);
}

#[test]
fn a_str_in_the_arena_becomes_the_name() {
    let mut words = std::vec![0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let mut names = Names::new();
    let append = string::new_str(&mut heap, b"append").unwrap().unwrap();
    assert_eq!(names.intern_value(&mut heap, append), Ok(Ok(APPEND)));
    assert_eq!(names.intern_value(&mut heap, APPEND), Ok(Ok(APPEND)));
    let first = string::new_str(&mut heap, b"spam").unwrap().unwrap();
    assert_eq!(names.intern_value(&mut heap, first), Ok(Ok(first)));
    assert_eq!(heap.flags(first), Ok(string::INTERNED));
    assert_eq!(names.intern_value(&mut heap, first), Ok(Ok(first)));
    assert_eq!(names.intern(&mut heap, b"spam"), Ok(Ok(first)));
    let second = string::new_str(&mut heap, b"spam").unwrap().unwrap();
    assert_eq!(names.intern_value(&mut heap, second), Ok(Ok(first)));
    let bytes = string::new_bytes(&mut heap, b"spam").unwrap();
    assert_eq!(names.intern_value(&mut heap, bytes), Err(Fault::Corrupt));
    assert_eq!(names.len(), 1);
}

#[test]
fn no_look_up_while_a_collection_runs() {
    let mut words = std::vec![0; 2048];
    let mut heap = Heap::new(&mut words).unwrap();
    let mut names = Names::new();
    let spam = names.intern(&mut heap, b"spam").unwrap().unwrap();
    heap.gc_start().unwrap();
    assert_eq!(names.intern(&mut heap, b"spam"), Err(Fault::Corrupt));
    assert_eq!(names.intern(&mut heap, b"append"), Err(Fault::Corrupt));
    assert_eq!(names.intern_value(&mut heap, spam), Err(Fault::Corrupt));
}
