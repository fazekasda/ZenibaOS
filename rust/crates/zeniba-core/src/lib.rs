//! Supervisor, processes, leases, timers and communication.
//!
//! Pure state machines. `DESIGN.md` states the rules that all of them share.

#![no_std]
#![forbid(unsafe_code)]

pub mod arenas;
mod buffers;
pub mod calendar;
pub mod codec;
mod events;
pub mod health;
pub mod i2c;
mod id;
pub mod input;
mod ipc;
pub mod jobs;
mod name;
mod ops;
pub mod pcf85063a;
mod pool;
pub mod power;
mod requests;
mod streams;
pub mod supervisor;
mod table;
mod timers;
mod topics;
pub mod turns;

#[cfg(test)]
mod model_tests;

pub use buffers::{BUFFER_COPY, BUFFER_HANDLES, BufferId, Buffers};
pub use events::{BUTTON_PRESS, BUTTON_RELEASE, EVENTS, Event, Events};
pub use id::{Generations, PROCESSES, ProcessId, Slot, WakeSet};
pub use ipc::{Closed, Ipc};
pub use name::{NAME_MAX, valid_name};
pub use ops::{Completion, OPERATIONS, OpId, Operations};
pub use pool::{BUFFER_PER_PROCESS, BUFFER_TOTAL, PAGE, POOL, Pool, STREAM_TOTAL};
pub use requests::{
    MESSAGE, OPEN_REQUESTS, QUEUE_DEPTH, RequestId, RequestValues, Requests, TIMEOUT_DEFAULT_MS,
    TIMEOUT_MAX_MS, Target, Token,
};
pub use streams::{STREAM_COPY, STREAM_ENDS, STREAM_MAX, STREAM_MIN, StreamEnd, StreamId, Streams};
pub use timers::{TIMERS, TimerId, Timers};
pub use topics::{
    News, SUBSCRIPTIONS, SubscriptionId, TOPIC_VALUE, TOPICS, TOPICS_PER_PUBLISHER, TopicValues,
    Topics,
};

/// Milliseconds since the badge started.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Time(pub u64);

/// Why a call was refused, or why an operation failed.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    /// The other side has no room now, or the thing is taken. Try again later.
    Busy,
    /// The caller already holds as many as it may.
    Limit,
    /// The other side of a conversation is gone.
    PeerGone,
    /// The deadline passed.
    Timeout,
    /// The id belongs to a process or a use that has ended.
    Stale,
    /// An argument can never be accepted.
    Invalid,
    /// Nothing has that name.
    Missing,
}
