//! Publish and subscribe for state such as "last temperature".
//!
//! A topic has a name, one publisher at a time and one value: the last one
//! published. The first publish of a name creates the topic. A subscriber gets
//! the value that is there and then every newer one. A topic is no queue: a
//! slow subscriber gets the newest value only. Each value carries a sequence
//! number, which counts the values of this publisher on this topic from 1. A
//! jump of more than 1 between two values of one subscription means that
//! values were skipped.
//!
//! A subscription may come before the topic. When the publisher ends or gives
//! the topic up, the value goes with it. Each subscriber of the name is told
//! once with [`News::PeerGone`] and keeps its subscription. It gets values
//! again when somebody publishes the name again, counted from 1. A subscriber
//! that did not look between two such losses is told once for both.
//!
//! The values lie in memory that the owner lends, which may be PSRAM.

use crate::Error;
use crate::id::{PROCESSES, PerProcess, ProcessId, WakeSet};
use crate::name::Name;
use crate::table::{Key, Table};

/// Bytes in one value.
pub const TOPIC_VALUE: usize = 512;
/// Topics that one process publishes at a time.
pub const TOPICS_PER_PUBLISHER: usize = 8;
/// Subscriptions that one process has at a time.
pub const SUBSCRIPTIONS: usize = 8;
/// Topics that can exist at once.
pub const TOPICS: usize = PROCESSES * TOPICS_PER_PUBLISHER;

/// Where [`Topics`] keeps the values: 16 KB. It may hold anything at the start.
pub type TopicValues = [[u8; TOPIC_VALUE]; TOPICS];

/// Names one subscription of one process.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SubscriptionId {
    process: ProcessId,
    key: Key,
}

impl SubscriptionId {
    pub const fn process(self) -> ProcessId {
        self.process
    }
}

/// What a subscription has for its process.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum News {
    /// A value that the subscription has not had.
    Value { length: usize, sequence: u64 },
    /// The publisher that the name had has ended or given the topic up.
    PeerGone,
}

#[derive(Clone, Copy)]
struct Topic {
    owner: ProcessId,
    name: Name,
    sequence: u64,
    length: usize,
}

#[derive(Clone, Copy)]
struct Subscription {
    name: Name,
    /// The sequence number of the last value handed out, 0 for none.
    seen: u64,
    /// A loss that the process has not been told.
    lost: bool,
    /// The lowest turn among those with news is served first.
    turn: u64,
}

struct Process {
    topics: [Option<Topic>; TOPICS_PER_PUBLISHER],
    subscriptions: Table<Subscription, SUBSCRIPTIONS>,
    /// Turns given so far.
    turns: u64,
}

/// The topics and subscriptions of all processes. Every method looks at no
/// more than `(SUBSCRIPTIONS + 1) * TOPICS` names, which `take` does, and
/// copies no more than [`TOPIC_VALUE`] bytes.
pub struct Topics<'m> {
    processes: PerProcess<Process>,
    /// The value of topic `i` of the process in slot `s` is at
    /// `s * TOPICS_PER_PUBLISHER + i`.
    values: &'m mut [[u8; TOPIC_VALUE]],
}

impl<'m> Topics<'m> {
    pub const fn new(values: &'m mut TopicValues) -> Self {
        let mut this = Self::empty();
        this.values = values;
        this
    }

    /// Without memory for values, see [`crate::Ipc::empty`].
    pub(crate) const fn empty() -> Self {
        Self {
            processes: PerProcess::new(),
            values: &mut [],
        }
    }

    pub(crate) fn lend(&mut self, values: &'m mut TopicValues) {
        self.values = values;
    }

    /// `Busy` while the slot still holds a process that was not closed.
    pub(crate) fn start(&mut self, process: ProcessId) -> Result<(), Error> {
        let empty = Process {
            topics: [None; TOPICS_PER_PUBLISHER],
            subscriptions: Table::new(),
            turns: 0,
        };
        self.processes.start(process, empty)
    }

    /// Drops the subscriptions and the topics of the process, and wakes those
    /// that subscribe to the topics.
    pub(crate) fn close_all(&mut self, process: ProcessId) -> Result<WakeSet, Error> {
        let closed = self.processes.close(process)?;
        let mut wake = WakeSet::EMPTY;
        for topic in closed.topics.iter().flatten() {
            self.for_subscribers(topic.name, &mut wake, |subscription| {
                subscription.seen = 0;
                subscription.lost = true;
            });
        }
        Ok(wake)
    }

    /// Sets the value of the topic, creates the topic if the name has none,
    /// and wakes every subscriber. It copies the bytes.
    ///
    /// `Invalid` for a bad name or more than [`TOPIC_VALUE`] bytes, `Busy`
    /// while another process publishes the name, `Limit` for a new topic when
    /// the process has [`TOPICS_PER_PUBLISHER`]. A caller that got `Busy` and
    /// wants to know when the name is free subscribes first and then publishes
    /// again.
    pub fn publish(
        &mut self,
        process: ProcessId,
        name: &str,
        bytes: &[u8],
    ) -> Result<WakeSet, Error> {
        let name = Name::parse(name).ok_or(Error::Invalid)?;
        if bytes.len() > TOPIC_VALUE {
            return Err(Error::Invalid);
        }
        let taken = self
            .find(name)
            .is_some_and(|(_, topic)| topic.owner != process);
        let topics = &mut self.processes.get_mut(process)?.topics;
        if taken {
            return Err(Error::Busy);
        }
        let own = |topic: &Option<Topic>| topic.is_some_and(|topic| topic.name == name);
        let index = topics
            .iter()
            .position(own)
            .or_else(|| topics.iter().position(Option::is_none))
            .ok_or(Error::Limit)?;
        let place = topics.get_mut(index).ok_or(Error::Limit)?;
        let value = self
            .values
            .get_mut(value_index(process, index))
            .and_then(|value| value.get_mut(..bytes.len()))
            .ok_or(Error::Invalid)?;
        value.copy_from_slice(bytes);
        let last = place.map_or(0, |topic| topic.sequence);
        *place = Some(Topic {
            owner: process,
            name,
            sequence: last.saturating_add(1),
            length: bytes.len(),
        });
        let mut wake = WakeSet::EMPTY;
        self.for_subscribers(name, &mut wake, |_| ());
        Ok(wake)
    }

    /// Gives the topic up and wakes its subscribers. `Missing` if the process
    /// does not publish the name.
    pub fn withdraw(&mut self, process: ProcessId, name: &str) -> Result<WakeSet, Error> {
        let name = Name::parse(name).ok_or(Error::Invalid)?;
        let topics = &mut self.processes.get_mut(process)?.topics;
        let place = topics
            .iter_mut()
            .find(|topic| topic.is_some_and(|topic| topic.name == name))
            .ok_or(Error::Missing)?;
        *place = None;
        let mut wake = WakeSet::EMPTY;
        self.for_subscribers(name, &mut wake, |subscription| {
            subscription.seen = 0;
            subscription.lost = true;
        });
        Ok(wake)
    }

    /// Subscribes to the name, whether or not the topic exists. A value that
    /// is there is news at once, which [`Self::take`] hands out. `Invalid` for
    /// a bad name, `Limit` if the process has [`SUBSCRIPTIONS`].
    pub fn subscribe(&mut self, process: ProcessId, name: &str) -> Result<SubscriptionId, Error> {
        let name = Name::parse(name).ok_or(Error::Invalid)?;
        let own = self.processes.get_mut(process)?;
        let subscription = Subscription {
            name,
            seen: 0,
            lost: false,
            turn: own.turns,
        };
        let key = own.subscriptions.insert(subscription).ok_or(Error::Limit)?;
        own.turns = own.turns.saturating_add(1);
        Ok(SubscriptionId { process, key })
    }

    /// `Stale` unless the subscription is the caller's and open.
    pub fn unsubscribe(&mut self, caller: ProcessId, id: SubscriptionId) -> Result<(), Error> {
        if caller != id.process {
            return Err(Error::Stale);
        }
        let own = self.processes.get_mut(caller)?;
        let removed = own.subscriptions.remove(id.key);
        removed.map(drop).ok_or(Error::Stale)
    }

    /// The news of the subscription that has waited longest for its turn, so
    /// that a busy topic does not hide the others. A value is copied to `into`,
    /// and its length is part of the news. A loss comes before the value of
    /// the next publisher.
    pub fn take(
        &mut self,
        process: ProcessId,
        into: &mut [u8; TOPIC_VALUE],
    ) -> Result<Option<(SubscriptionId, News)>, Error> {
        let next = self
            .processes
            .get(process)?
            .subscriptions
            .iter()
            .filter(|(_, subscription)| self.has_news(subscription))
            .min_by_key(|(_, subscription)| subscription.turn)
            .map(|(key, subscription)| (key, *subscription));
        let Some((key, _)) = next else {
            return Ok(None);
        };
        let id = SubscriptionId { process, key };
        let news = self.take_of(id, into)?;
        Ok(news.map(|news| (id, news)))
    }

    /// Whether [`Self::take_of`] has something for the subscription.
    pub fn waiting(&self, id: SubscriptionId) -> Result<bool, Error> {
        let subscription = self.subscription(id)?;
        Ok(self.has_news(&subscription))
    }

    /// The news of one subscription, as [`Self::take`] gives it. `Stale`
    /// unless the subscription is open.
    pub fn take_of(
        &mut self,
        id: SubscriptionId,
        into: &mut [u8; TOPIC_VALUE],
    ) -> Result<Option<News>, Error> {
        let news = self.look_of(id, into)?;
        match news {
            Some(News::Value { sequence, .. }) => self.seen(id, sequence)?,
            Some(News::PeerGone) => {
                self.mark(id, |subscription| subscription.lost = false)?;
            }
            None => {}
        }
        Ok(news)
    }

    /// What [`Self::take_of`] would hand out, which stays news: for a
    /// subscriber that takes a value only once it has made it.
    pub fn look_of(
        &self,
        id: SubscriptionId,
        into: &mut [u8; TOPIC_VALUE],
    ) -> Result<Option<News>, Error> {
        let subscription = self.subscription(id)?;
        if !self.has_news(&subscription) {
            return Ok(None);
        }
        if subscription.lost {
            return Ok(Some(News::PeerGone));
        }
        let Some((index, topic)) = self.find(subscription.name) else {
            return Ok(None);
        };
        let value = self.values.get(index).and_then(|v| v.get(..topic.length));
        if let Some((from, to)) = value.zip(into.get_mut(..topic.length)) {
            to.copy_from_slice(from);
        }
        Ok(Some(News::Value {
            length: topic.length,
            sequence: topic.sequence,
        }))
    }

    /// The subscriber has the value with this `sequence`, which
    /// [`Self::look_of`] showed. A publisher that has gone meanwhile is still
    /// to be told.
    pub fn seen(&mut self, id: SubscriptionId, sequence: u64) -> Result<(), Error> {
        self.mark(id, |subscription| {
            if !subscription.lost {
                subscription.seen = sequence;
            }
        })
    }

    /// Changes the subscription, which has had its turn with this.
    fn mark(
        &mut self,
        id: SubscriptionId,
        change: impl FnOnce(&mut Subscription),
    ) -> Result<(), Error> {
        let mut subscription = self.subscription(id)?;
        change(&mut subscription);
        let SubscriptionId { process, key } = id;
        let own = self.processes.get_mut(process)?;
        subscription.turn = own.turns;
        own.turns = own.turns.saturating_add(1);
        if let Some(stored) = own.subscriptions.get_mut(key) {
            *stored = subscription;
        }
        Ok(())
    }

    fn subscription(&self, id: SubscriptionId) -> Result<Subscription, Error> {
        let own = self.processes.get(id.process)?;
        let found = own.subscriptions.iter().find(|(key, _)| *key == id.key);
        found.map(|(_, found)| *found).ok_or(Error::Stale)
    }

    fn has_news(&self, subscription: &Subscription) -> bool {
        subscription.lost
            || self
                .find(subscription.name)
                .is_some_and(|(_, topic)| topic.sequence != subscription.seen)
    }

    /// The topic of the name and where its value lies.
    fn find(&self, name: Name) -> Option<(usize, Topic)> {
        self.processes.values().find_map(|process| {
            process
                .topics
                .iter()
                .enumerate()
                .find_map(|(index, topic)| {
                    let topic = (*topic).filter(|topic| topic.name == name)?;
                    Some((value_index(topic.owner, index), topic))
                })
        })
    }

    /// Changes each subscription to the name and marks its process to be woken.
    fn for_subscribers(
        &mut self,
        name: Name,
        wake: &mut WakeSet,
        change: impl Fn(&mut Subscription),
    ) {
        for (slot, process) in self.processes.iter_mut() {
            for subscription in process.subscriptions.values_mut() {
                if subscription.name == name {
                    change(subscription);
                    wake.insert(slot);
                }
            }
        }
    }
}

fn value_index(owner: ProcessId, index: usize) -> usize {
    owner.slot() as usize * TOPICS_PER_PUBLISHER + index
}

#[cfg(test)]
mod tests;
