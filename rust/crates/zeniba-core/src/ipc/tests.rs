extern crate std;

use std::vec;

use super::*;
use crate::{
    Event, Generations, MESSAGE, PAGE, Slot, StreamEnd, TIMEOUT_DEFAULT_MS, TOPIC_VALUE, TOPICS,
    Target, Time,
};

const FG: Slot = Slot::Foreground;
const WK: Slot = Slot::Background0;

#[test]
fn the_end_of_a_process_reaches_every_part_and_hands_back_its_results() {
    // Declared first: the `Ipc` below borrows it as long as the others.
    let mut second = (
        [[0; MESSAGE]; 16],
        [[0; TOPIC_VALUE]; TOPICS],
        vec![0; PAGE],
    );
    let mut requests = [[0; MESSAGE]; 16];
    let mut topics = [[0; TOPIC_VALUE]; TOPICS];
    let mut pool = vec![0; 16 * PAGE];
    // As the image does it, which has to keep an `Ipc` off its stack.
    let mut ipc = Ipc::empty();
    // Without its memory it takes no process, so nothing can send.
    assert_eq!(ipc.start(Generations::new().issue(FG)), Err(Error::Invalid));
    assert_eq!(ipc.lend(&mut requests, &mut topics, &mut pool), Ok(()));
    let again = ipc.lend(&mut second.0, &mut second.1, &mut second.2);
    assert_eq!(again, Err(Error::Busy));
    let mut generations = Generations::new();
    let client = generations.issue(FG);
    let server = generations.issue(WK);
    ipc.start(client).unwrap();
    ipc.start(server).unwrap();
    assert_eq!(ipc.start(server), Err(Error::Busy));

    ipc.requests.register(server, "weather").unwrap();
    let target = Target::Name("weather");
    let (request, _) = ipc
        .requests
        .request(client, target, &[1], Time(0), TIMEOUT_DEFAULT_MS)
        .unwrap();
    ipc.topics.subscribe(client, "temperature").unwrap();
    let _ = ipc.topics.publish(server, "temperature", &[2]).unwrap();
    let (stream, handle) = ipc
        .streams
        .create(&mut ipc.pool, client, StreamEnd::Reader, 4096, server)
        .unwrap();
    ipc.streams.accept(server, &handle).unwrap();
    let buffer = ipc.buffers.create(&mut ipc.pool, server, 1).unwrap();
    ipc.buffers.seal(buffer).unwrap();
    let grant = ipc.buffers.grant(buffer, client).unwrap();
    let operation = ipc.operations.open(server).unwrap();
    let done = Completion {
        status: Ok(()),
        words: [1, 2],
    };
    let _ = ipc.operations.complete(operation, done).unwrap();
    ipc.timers.once(server, Time(0), 5).unwrap();
    let _ = ipc.events.post(server, Event { kind: 1, arg: 2 }).unwrap();

    let closed = ipc.close_all(server).unwrap();
    assert_eq!(closed.wake, WakeSet::of(FG));
    assert_eq!(closed.results[0], Some(done));
    assert_eq!(closed.results.iter().flatten().count(), 1);
    assert_eq!(ipc.close_all(server), Err(Error::Stale));
    assert_eq!(ipc.timers.next_deadline(), None);

    let mut into = [0; MESSAGE];
    let ending = ipc.requests.take_reply(client, request, &mut into);
    assert_eq!(ending, Ok(Some(Err(Error::PeerGone))));
    let read = ipc.streams.read(&ipc.pool, stream, &mut into);
    assert_eq!(read, Err(Error::PeerGone));
    assert_eq!(ipc.buffers.accept(client, &grant), Err(Error::Stale));

    let _ = ipc.close_all(client).unwrap();
    assert_eq!(ipc.pool.used_pages(), (0, 0, 0));
}

#[test]
fn the_wake_ups_of_topics_and_streams_are_in_the_union() {
    let mut requests = [[0; MESSAGE]; 16];
    let mut topics = [[0; TOPIC_VALUE]; TOPICS];
    let mut pool = vec![0; 16 * PAGE];
    let mut ipc = Ipc::new(&mut requests, &mut topics, &mut pool);
    let mut generations = Generations::new();
    let dying = generations.issue(FG);
    let subscriber = generations.issue(WK);
    let reader = generations.issue(Slot::Background1);
    for process in [dying, subscriber, reader] {
        ipc.start(process).unwrap();
    }
    ipc.topics.subscribe(subscriber, "t").unwrap();
    let _ = ipc.topics.publish(dying, "t", &[1]).unwrap();
    let (_, handle) = ipc
        .streams
        .create(&mut ipc.pool, dying, StreamEnd::Writer, 4096, reader)
        .unwrap();
    ipc.streams.accept(reader, &handle).unwrap();

    let mut expected = WakeSet::of(WK);
    expected.insert(Slot::Background1);
    assert_eq!(ipc.close_all(dying).unwrap().wake, expected);
}

#[test]
fn one_deadline_and_one_expiry_cover_requests_and_timers() {
    let mut requests = [[0; MESSAGE]; 16];
    let mut topics = [[0; TOPIC_VALUE]; TOPICS];
    let mut pool = vec![0; 16 * PAGE];
    let mut ipc = Ipc::new(&mut requests, &mut topics, &mut pool);
    let mut generations = Generations::new();
    let client = generations.issue(FG);
    let server = generations.issue(WK);
    ipc.start(client).unwrap();
    ipc.start(server).unwrap();
    assert_eq!(ipc.next_deadline(), None);
    ipc.timers.once(server, Time(0), 50).unwrap();
    assert_eq!(ipc.next_deadline(), Some(Time(50)));
    ipc.requests.register(server, "s").unwrap();
    let _ = ipc
        .requests
        .request(client, Target::Name("s"), &[], Time(0), 20)
        .unwrap();
    assert_eq!(ipc.next_deadline(), Some(Time(20)));
    assert!(ipc.expire(Time(19)).is_empty());
    assert_eq!(ipc.expire(Time(20)), WakeSet::of(FG));
    assert_eq!(ipc.next_deadline(), Some(Time(50)));
    assert_eq!(ipc.expire(Time(50)), WakeSet::of(WK));
    assert_eq!(ipc.next_deadline(), None);
}
