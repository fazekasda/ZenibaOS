use zeniba_py::{Answer, Files, Stat};

use super::*;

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
    assert_eq!(later(remote.stat(b"a/main.py")), operation);
    assert_eq!(carry(&mut remote, &mut volume), operation);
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
    later(remote.read(b"a/main.py", 7, 2, &mut into));
    let (operation, ask) = remote.take().unwrap();
    assert_eq!(
        ask.call,
        Call::Read {
            mark: 7,
            offset: 2,
            len: CHUNK as u16
        }
    );
    assert!(remote.reply(operation, ask.reply(&mut volume)));
    assert!(matches!(
        remote.read(b"a/main.py", 7, 2, &mut into),
        Answer::Now(6)
    ));
    assert_eq!(&into[..6], b"int(1)");
    later(remote.read(b"b", 0, 0, &mut into));
    carry(&mut remote, &mut volume);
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
    assert!(matches!(remote.stat(b"3"), Answer::Failed(_)));
    let (operation, _) = remote.take().unwrap();
    assert_eq!(operation, first);
    // The task had no room for it.
    remote.keep(operation);
    assert_eq!(remote.take().unwrap().0, first);
    assert_eq!(remote.take().unwrap().0, second);
    assert!(remote.take().is_none());
}

#[test]
fn a_reply_that_nobody_fetched_gives_way() {
    let (mut remote, mut volume) = (Remote::new(), volume());
    let first = later(remote.stat(b"1"));
    carry(&mut remote, &mut volume);
    later(remote.stat(b"2"));
    // The first was given up, so its place takes the third.
    later(remote.stat(b"3"));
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
