extern crate std;

use super::*;
use crate::{Generations, Slot, WakeSet};

const FG: Slot = Slot::Foreground;
const WK: Slot = Slot::Background0;

fn empty() -> TopicValues {
    [[0; TOPIC_VALUE]; TOPICS]
}

struct Bench<'m> {
    generations: Generations,
    topics: Topics<'m>,
}

impl<'m> Bench<'m> {
    fn new(values: &'m mut TopicValues) -> Self {
        Self {
            generations: Generations::new(),
            topics: Topics::new(values),
        }
    }

    fn launch(&mut self, slot: Slot) -> ProcessId {
        let process = self.generations.issue(slot);
        self.topics.start(process).unwrap();
        process
    }

    /// Publishes where the wake-ups do not matter.
    fn publish(&mut self, process: ProcessId, name: &str, bytes: &[u8]) {
        let _ = self.topics.publish(process, name, bytes).unwrap();
    }

    /// The next news, with the first byte of a value or 0.
    fn take(&mut self, process: ProcessId) -> Option<(SubscriptionId, News, u8)> {
        let mut into = [0; TOPIC_VALUE];
        let taken = self.topics.take(process, &mut into).unwrap();
        taken.map(|(id, news)| (id, news, into[0]))
    }
}

fn value(length: usize, sequence: u64) -> News {
    News::Value { length, sequence }
}

#[test]
fn a_subscriber_gets_the_last_value_and_then_the_newest() {
    let mut values = empty();
    let mut bench = Bench::new(&mut values);
    let publisher = bench.launch(FG);
    let subscriber = bench.launch(WK);
    let woken = bench.topics.publish(publisher, "temp", &[1, 2]).unwrap();
    assert!(woken.is_empty());
    bench.publish(publisher, "temp", &[3]);
    let id = bench.topics.subscribe(subscriber, "temp").unwrap();
    assert_eq!(bench.take(subscriber), Some((id, value(1, 2), 3)));
    assert_eq!(bench.take(subscriber), None);

    for byte in 4..7 {
        assert_eq!(
            bench.topics.publish(publisher, "temp", &[byte; 3]),
            Ok(WakeSet::of(WK))
        );
    }
    assert_eq!(bench.take(subscriber), Some((id, value(3, 5), 6)));
    assert_eq!(bench.take(subscriber), None);
    bench.publish(publisher, "temp", &[]);
    assert_eq!(bench.take(subscriber), Some((id, value(0, 6), 0)));
}

#[test]
fn a_subscription_waits_and_a_name_has_one_publisher() {
    let mut values = empty();
    let mut bench = Bench::new(&mut values);
    let publisher = bench.launch(FG);
    let other = bench.launch(WK);
    let id = bench.topics.subscribe(other, "temp").unwrap();
    assert_eq!(bench.take(other), None);
    assert_eq!(
        bench.topics.publish(publisher, "temp", &[7]),
        Ok(WakeSet::of(WK))
    );
    assert_eq!(bench.topics.publish(other, "temp", &[8]), Err(Error::Busy));
    assert_eq!(bench.topics.withdraw(other, "temp"), Err(Error::Missing));
    assert_eq!(bench.take(other), Some((id, value(1, 1), 7)));
}

#[test]
fn a_lost_publisher_is_told_once_and_takes_its_value() {
    let mut values = empty();
    let mut bench = Bench::new(&mut values);
    let publisher = bench.launch(FG);
    let early = bench.launch(WK);
    let id = bench.topics.subscribe(early, "temp").unwrap();
    bench.publish(publisher, "temp", &[1]);
    assert_eq!(bench.take(early), Some((id, value(1, 1), 1)));

    assert_eq!(bench.topics.close_all(publisher), Ok(WakeSet::of(WK)));
    let late = bench.launch(Slot::Repl);
    let late_id = bench.topics.subscribe(late, "temp").unwrap();
    assert_eq!(bench.take(late), None);
    assert_eq!(bench.take(early), Some((id, News::PeerGone, 0)));
    assert_eq!(bench.take(early), None);

    let next = bench.launch(FG);
    bench.publish(next, "temp", &[2]);
    assert_eq!(bench.take(early), Some((id, value(1, 1), 2)));
    assert_eq!(bench.take(late), Some((late_id, value(1, 1), 2)));
}

#[test]
fn a_withdrawn_topic_is_told_before_the_next_value() {
    let mut values = empty();
    let mut bench = Bench::new(&mut values);
    let publisher = bench.launch(FG);
    let subscriber = bench.launch(WK);
    let id = bench.topics.subscribe(subscriber, "temp").unwrap();
    bench.publish(publisher, "temp", &[1]);
    assert_eq!(bench.take(subscriber), Some((id, value(1, 1), 1)));

    // Two losses before the next look are told once.
    for byte in [2, 3] {
        assert_eq!(
            bench.topics.withdraw(publisher, "temp"),
            Ok(WakeSet::of(WK))
        );
        assert_eq!(
            bench.topics.withdraw(publisher, "temp"),
            Err(Error::Missing)
        );
        bench.publish(publisher, "temp", &[byte]);
    }
    assert_eq!(bench.take(subscriber), Some((id, News::PeerGone, 0)));
    assert_eq!(bench.take(subscriber), Some((id, value(1, 1), 3)));
    assert_eq!(bench.take(subscriber), None);
}

#[test]
fn limits_and_bad_arguments() {
    let mut values = empty();
    let mut bench = Bench::new(&mut values);
    let process = bench.launch(FG);
    let names = ["a", "b", "c", "d", "e", "f", "g", "h"];
    assert_eq!(names.len(), TOPICS_PER_PUBLISHER);
    let long = [9; TOPIC_VALUE + 1];
    assert_eq!(
        bench.topics.publish(process, "a", &long),
        Err(Error::Invalid)
    );
    assert_eq!(bench.topics.publish(process, "A", &[]), Err(Error::Invalid));
    assert_eq!(bench.topics.subscribe(process, ""), Err(Error::Invalid));
    for name in names {
        let full = &long[..TOPIC_VALUE];
        assert!(bench.topics.publish(process, name, full).is_ok());
    }
    assert_eq!(bench.topics.publish(process, "i", &[]), Err(Error::Limit));
    // A topic that exists still takes values, and a withdrawn one makes room.
    assert!(bench.topics.publish(process, "h", &[1]).is_ok());
    assert!(bench.topics.withdraw(process, "a").is_ok());
    assert!(bench.topics.publish(process, "i", &[]).is_ok());

    assert_eq!(names.len(), SUBSCRIPTIONS);
    let ids = names.map(|name| bench.topics.subscribe(process, name).unwrap());
    assert_eq!(bench.topics.subscribe(process, "a"), Err(Error::Limit));
    let other = bench.launch(WK);
    assert_eq!(bench.topics.unsubscribe(other, ids[1]), Err(Error::Stale));
    assert_eq!(bench.topics.unsubscribe(process, ids[1]), Ok(()));
    assert_eq!(bench.topics.unsubscribe(process, ids[1]), Err(Error::Stale));
    let again = bench.topics.subscribe(process, "b").unwrap();
    assert_ne!(again, ids[1]);
}

#[test]
fn a_busy_topic_does_not_hide_the_others() {
    let mut values = empty();
    let mut bench = Bench::new(&mut values);
    let publisher = bench.launch(FG);
    let subscriber = bench.launch(WK);
    let busy = bench.topics.subscribe(subscriber, "busy").unwrap();
    let calm = bench.topics.subscribe(subscriber, "calm").unwrap();
    bench.publish(publisher, "calm", &[1]);
    bench.publish(publisher, "busy", &[2]);
    assert_eq!(bench.take(subscriber), Some((busy, value(1, 1), 2)));
    bench.publish(publisher, "busy", &[3]);
    assert_eq!(bench.take(subscriber), Some((calm, value(1, 1), 1)));
    bench.publish(publisher, "calm", &[4]);
    assert_eq!(bench.take(subscriber), Some((busy, value(1, 2), 3)));
    assert_eq!(bench.take(subscriber), Some((calm, value(1, 2), 4)));
}

#[test]
fn nothing_of_a_dead_process_reaches_its_replacement() {
    let mut values = empty();
    let mut bench = Bench::new(&mut values);
    let old = bench.launch(FG);
    bench.publish(old, "temp", &[1]);
    let id = bench.topics.subscribe(old, "temp").unwrap();
    let new = bench.generations.issue(FG);
    assert_eq!(bench.topics.start(new), Err(Error::Busy));
    assert_eq!(bench.topics.close_all(new), Err(Error::Stale));
    // Its own subscription is gone before its topic is, so nobody is woken.
    assert_eq!(bench.topics.close_all(old), Ok(WakeSet::EMPTY));
    bench.topics.start(new).unwrap();
    assert_eq!(bench.take(new), None);
    let mut into = [0; TOPIC_VALUE];
    assert_eq!(bench.topics.publish(old, "temp", &[]), Err(Error::Stale));
    assert_eq!(bench.topics.withdraw(old, "temp"), Err(Error::Stale));
    assert_eq!(bench.topics.subscribe(old, "temp"), Err(Error::Stale));
    assert_eq!(bench.topics.unsubscribe(old, id), Err(Error::Stale));
    assert_eq!(bench.topics.unsubscribe(new, id), Err(Error::Stale));
    assert_eq!(bench.topics.take(old, &mut into), Err(Error::Stale));
    assert_eq!(bench.topics.close_all(old), Err(Error::Stale));
}

#[test]
fn two_publishers_keep_their_own_values() {
    let mut values = empty();
    let mut bench = Bench::new(&mut values);
    let first = bench.launch(FG);
    let second = bench.launch(WK);
    let reader = bench.launch(Slot::Repl);
    let temp = bench.topics.subscribe(reader, "temp").unwrap();
    let wind = bench.topics.subscribe(reader, "wind").unwrap();
    bench.publish(first, "temp", &[1]);
    bench.publish(second, "wind", &[2, 2]);
    assert_eq!(bench.take(reader), Some((temp, value(1, 1), 1)));
    assert_eq!(bench.take(reader), Some((wind, value(2, 1), 2)));
    bench.publish(second, "wind", &[3]);
    assert_eq!(bench.take(reader), Some((wind, value(1, 2), 3)));
    assert_eq!(bench.take(reader), None);
}

#[test]
fn two_subscriptions_to_one_name_each_get_the_value() {
    let mut values = empty();
    let mut bench = Bench::new(&mut values);
    let publisher = bench.launch(FG);
    let subscriber = bench.launch(WK);
    let first = bench.topics.subscribe(subscriber, "temp").unwrap();
    let second = bench.topics.subscribe(subscriber, "temp").unwrap();
    bench.publish(publisher, "temp", &[1]);
    assert_eq!(bench.take(subscriber), Some((first, value(1, 1), 1)));
    assert_eq!(bench.take(subscriber), Some((second, value(1, 1), 1)));
    assert_eq!(bench.take(subscriber), None);
    assert_eq!(bench.topics.unsubscribe(subscriber, first), Ok(()));
    bench.publish(publisher, "temp", &[2]);
    assert_eq!(bench.take(subscriber), Some((second, value(1, 2), 2)));
    assert_eq!(bench.take(subscriber), None);
}

#[test]
fn a_dead_subscriber_with_news_leaves_the_others_theirs() {
    let mut values = empty();
    let mut bench = Bench::new(&mut values);
    let publisher = bench.launch(FG);
    let dying = bench.launch(WK);
    let staying = bench.launch(Slot::Repl);
    let _ = bench.topics.subscribe(dying, "temp").unwrap();
    let id = bench.topics.subscribe(staying, "temp").unwrap();
    bench.publish(publisher, "temp", &[1]);
    assert_eq!(bench.topics.close_all(dying), Ok(WakeSet::EMPTY));
    assert_eq!(
        bench.topics.publish(publisher, "temp", &[2]),
        Ok(WakeSet::of(Slot::Repl))
    );
    assert_eq!(bench.take(staying), Some((id, value(1, 2), 2)));
}

#[test]
fn a_loss_reaches_one_that_never_looked() {
    let mut values = empty();
    let mut bench = Bench::new(&mut values);
    let publisher = bench.launch(FG);
    let subscriber = bench.launch(WK);
    let id = bench.topics.subscribe(subscriber, "temp").unwrap();
    bench.publish(publisher, "temp", &[1]);
    assert_eq!(bench.topics.close_all(publisher), Ok(WakeSet::of(WK)));
    assert_eq!(bench.take(subscriber), Some((id, News::PeerGone, 0)));
    assert_eq!(bench.take(subscriber), None);
}
