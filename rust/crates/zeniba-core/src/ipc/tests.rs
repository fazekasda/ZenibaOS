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
    let mut requests = [[0; MESSAGE]; 16];
    let mut topics = [[0; TOPIC_VALUE]; TOPICS];
    let mut pool = vec![0; 16 * PAGE];
    let mut ipc = Ipc::new(&mut requests, &mut topics, &mut pool);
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
