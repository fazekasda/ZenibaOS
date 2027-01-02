extern crate std;

use zeniba_py::{Answer, Files, Stat};

use std::vec::Vec;

use zeniba_core::Time;

use super::*;
use crate::app::{AppFiles, Probe, Probed};

/// A volume of files in memory, which answers at once.
struct Volume(&'static [u8], &'static [u8]);

impl Files for Volume {
    fn stat(&mut self, path: &[u8]) -> Answer<Stat> {
        Answer::Now(match (path == self.0).then_some(self.1) {
            Some(data) => Stat::File {
                size: data.len() as u32,
                mark: 7,
            },
            None => Stat::Missing,
        })
    }

    fn read(&mut self, path: &[u8], _: u32, offset: u32, into: &mut [u8]) -> Answer<usize> {
        let Some(data) = (path == self.0).then_some(self.1) else {
            return Answer::Failed(2);
        };
        let from = data.get(offset as usize..).unwrap_or_default();
        let len = from.len().min(into.len());
        into[..len].copy_from_slice(&from[..len]);
        Answer::Now(len)
    }
}

fn volume() -> Volume {
    Volume(b"a/main.py", b"print(1)")
}

fn later<T>(answer: Answer<T>) -> u32 {
    match answer {
        Answer::Later(operation) => operation,
        _ => panic!("the call was answered"),
    }
}

/// Carries the one call that waits to the volume and back.
fn carry(remote: &mut Remote, volume: &mut Volume) -> u32 {
    let (operation, ask) = remote.take().unwrap();
    assert!(remote.take().is_none());
    assert!(remote.reply(operation, ask.reply(volume)));
    operation
}

#[test]
fn a_call_is_carried_to_the_volume_and_answers_when_it_is_made_again() {
    let (mut remote, mut volume) = (Remote::new(), volume());
    let operation = later(remote.stat(b"a/main.py"));
    assert!(operation >= 1 << 31);
    // Made again before the reply: the same operation, and nothing more to carry
    // once it is taken.
    remote.resume(Some(operation));
    assert_eq!(later(remote.stat(b"a/main.py")), operation);
    assert_eq!(carry(&mut remote, &mut volume), operation);
    remote.resume(Some(operation));
    assert!(matches!(
        remote.stat(b"a/main.py"),
        Answer::Now(Stat::File { size: 8, mark: 7 })
    ));
    // Fetched: the next call asks again.
    assert_ne!(later(remote.stat(b"a/main.py")), operation);
}

#[test]
fn a_read_brings_the_bytes_and_at_most_a_chunk() {
    let (mut remote, mut volume) = (Remote::new(), volume());
    let mut into = [0; 2 * CHUNK];
    let first = later(remote.read(b"a/main.py", 7, 2, &mut into));
    let (operation, ask) = remote.take().unwrap();
    assert_eq!(operation, first);
    assert_eq!(
        ask.call,
        Call::Read {
            mark: 7,
            offset: 2,
            len: CHUNK as u16
        }
    );
    assert!(remote.reply(operation, ask.reply(&mut volume)));
    remote.resume(Some(operation));
    assert!(matches!(
        remote.read(b"a/main.py", 7, 2, &mut into),
        Answer::Now(6)
    ));
    assert_eq!(&into[..6], b"int(1)");
    let second = later(remote.read(b"b", 0, 0, &mut into));
    carry(&mut remote, &mut volume);
    remote.resume(Some(second));
    assert!(matches!(
        remote.read(b"b", 0, 0, &mut into),
        Answer::Failed(2)
    ));
}

#[test]
fn two_calls_are_under_way_at_most_and_a_kept_one_is_taken_again() {
    let mut remote = Remote::new();
    let first = later(remote.stat(b"1"));
    let second = later(remote.stat(b"2"));
    later(remote.stat(b"3"));
    assert!(matches!(remote.stat(b"4"), Answer::Failed(_)));
    let (operation, _) = remote.take().unwrap();
    assert_eq!(operation, first);
    // The task had no room for it.
    remote.keep(operation);
    assert_eq!(remote.take().unwrap().0, first);
    assert_eq!(remote.take().unwrap().0, second);
    assert!(remote.take().is_some());
    assert!(remote.take().is_none());
}

#[test]
fn a_reply_that_nobody_fetched_gives_way() {
    let (mut remote, mut volume) = (Remote::new(), volume());
    let first = later(remote.stat(b"1"));
    carry(&mut remote, &mut volume);
    later(remote.stat(b"2"));
    later(remote.stat(b"3"));
    // The first was given up, so its place takes the fourth.
    later(remote.stat(b"4"));
    // A late second reply for the first finds nothing.
    assert!(!remote.reply(first, Reply::Failed(5)));
}

#[test]
fn a_path_that_no_app_can_name_fails() {
    let mut remote = Remote::new();
    let long = [b'a'; FULL + 1];
    assert!(matches!(remote.stat(&long), Answer::Failed(_)));
    assert!(remote.take().is_none());
}

#[test]
fn an_equal_call_is_one_of_its_own() {
    let mut remote = Remote::new();
    let first = later(remote.stat(b"a"));
    let second = later(remote.stat(b"a"));
    assert_ne!(first, second);
    let (one, _) = remote.take().unwrap();
    let (two, _) = remote.take().unwrap();
    assert!(remote.reply(one, Reply::Failed(1)));
    assert!(remote.reply(two, Reply::Failed(2)));
    // A new call does not get what waits for another.
    let third = later(remote.stat(b"a"));
    assert!(third != first && third != second);
    // The older of two is fetched as well as the newer.
    for (operation, errno) in [(second, 2), (first, 1)] {
        remote.resume(Some(operation));
        assert!(matches!(remote.stat(b"a"), Answer::Failed(e) if e == errno));
    }
}

/// What the test knows of one call that is kept.
#[derive(Clone, Copy)]
struct Kept {
    operation: u32,
    name: u8,
    sent: bool,
    reply: Option<i32>,
    given_up: bool,
}

/// xorshift, so that a failure comes again.
fn random(state: &mut u64, below: usize) -> usize {
    *state ^= *state << 13;
    *state ^= *state >> 7;
    *state ^= *state << 17;
    (*state % below as u64) as usize
}

#[test]
fn calls_replies_cancels_and_new_processes_in_any_order() {
    const NAMES: [&[u8]; 2] = [b"a", b"b"];
    for seed in 1..=200_u64 {
        let mut state = seed.wrapping_mul(0x9e37_79b9_7f4a_7c15);
        let mut remote = Remote::new();
        let mut model: Vec<Kept> = Vec::new();
        // Every operation of every process so far, and the ones taken.
        let mut issued = Vec::new();
        let mut taken = Vec::new();
        for _ in 0..400 {
            match random(&mut state, 7) {
                // A new call. Two frames at most wait at once.
                0 if model.iter().filter(|kept| !kept.given_up).count() < 2
                    && model.len() < OPEN =>
                {
                    let name = random(&mut state, 2) as u8;
                    let operation = later(remote.stat(NAMES[usize::from(name)]));
                    assert!(!issued.contains(&operation), "seed {seed}");
                    issued.push(operation);
                    model.push(Kept {
                        operation,
                        name,
                        sent: false,
                        reply: None,
                        given_up: false,
                    });
                }
                1 => match remote.take() {
                    Some((operation, ask)) => {
                        let kept = model.iter_mut().find(|kept| kept.operation == operation);
                        let kept = kept.unwrap();
                        assert!(!kept.sent, "seed {seed}");
                        assert_eq!(ask.path(), NAMES[usize::from(kept.name)]);
                        kept.sent = true;
                        taken.push(operation);
                    }
                    None => assert!(model.iter().all(|kept| kept.sent), "seed {seed}"),
                },
                // A reply for any call that was ever sent.
                2 if !taken.is_empty() => {
                    let operation = taken[random(&mut state, taken.len())];
                    let errno = random(&mut state, 1000) as i32 + 1;
                    let kept = model
                        .iter_mut()
                        .find(|kept| kept.operation == operation && kept.reply.is_none());
                    let expected = kept.is_some();
                    if let Some(kept) = kept {
                        kept.reply = Some(errno);
                    }
                    let took = remote.reply(operation, Reply::Failed(errno));
                    assert_eq!(took, expected, "seed {seed}");
                }
                // A frame makes its call again.
                3 if !model.is_empty() => {
                    let at = random(&mut state, model.len());
                    let kept = model[at];
                    if kept.given_up {
                        continue;
                    }
                    remote.resume(Some(kept.operation));
                    match remote.stat(NAMES[usize::from(kept.name)]) {
                        Answer::Failed(errno) => {
                            assert_eq!(kept.reply, Some(errno), "seed {seed}");
                            model.remove(at);
                        }
                        Answer::Later(operation) => {
                            assert_eq!(kept.reply, None, "seed {seed}");
                            assert_eq!(operation, kept.operation, "seed {seed}");
                        }
                        Answer::Now(_) => panic!("seed {seed}: an answer from nowhere"),
                    }
                }
                // The frame of a call is gone.
                4 if !model.is_empty() => {
                    let at = random(&mut state, model.len());
                    model[at].given_up = true;
                }
                5 => {
                    for kept in model.iter().filter(|kept| kept.given_up) {
                        remote.forget(kept.operation);
                    }
                    model.retain(|kept| !kept.given_up);
                }
                6 if random(&mut state, 8) == 0 => {
                    remote.clear();
                    model.clear();
                }
                _ => {}
            }
            let mut kept: Vec<_> = model.iter().map(|kept| kept.operation).collect();
            let mut held: Vec<_> = remote.operations().into_iter().flatten().collect();
            kept.sort_unstable();
            held.sort_unstable();
            assert_eq!(held, kept, "seed {seed}");
        }
    }
}

#[test]
fn a_probe_over_a_remote_drive_ends() {
    let mut volume = Volume(b"rust-apps/a/main.py", b"pass");
    let mut files = AppFiles::new(Remote::new(), "a").unwrap();
    let mut probe = Probe::new();
    for now in 0..100 {
        match probe.step(&mut files, Time(now)) {
            Probed::Done(found) => {
                assert_eq!(found.unwrap().entry, "main.py");
                return;
            }
            Probed::Waits(operation) => {
                carry(&mut files.drive, &mut volume);
                assert!(probe.deliver(operation, Time(now)));
            }
        }
    }
    panic!("the probe does not end");
}
