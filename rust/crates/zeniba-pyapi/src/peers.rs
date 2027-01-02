//! What one process has with others: its service, its subscriptions and the
//! requests it has taken, as the module `ipc` asks and the runner serves.
//!
//! Every receiving call takes in the second part of its wait. Until the
//! program has the value it stays in [`Peers`], so a wait that ends otherwise
//! leaves it for the next call of the same object.

use core::num::NonZeroU64;

use zeniba_core::{Error, Ipc, ProcessId, Time, TimerId, WakeSet};
use zeniba_core::{MESSAGE, News, RequestId, SubscriptionId, Target, Token};

use crate::process::{Short, cancel};

/// The longest name of a service or topic.
pub(crate) const NAME_MAX: usize = zeniba_core::NAME_MAX;
/// Subscriptions at once, as `zeniba-core` allows.
const SUBSCRIPTIONS: usize = zeniba_core::SUBSCRIPTIONS;
/// Requests that were taken and not answered, the oldest of which goes.
const CALLS: usize = 8;

pub(crate) type Name = Short<NAME_MAX>;

/// What `ipc` waits for.
#[derive(Clone, Copy)]
pub(crate) enum Ask {
    Serve {
        number: NonZeroU64,
        name: Name,
    },
    Subscribe {
        number: NonZeroU64,
        name: Name,
    },
    Publish {
        name: Name,
    },
    Unpublish {
        name: Name,
    },
    Request {
        name: Name,
        timeout_ms: u32,
        sent: Option<RequestId>,
    },
    Reply {
        call: NonZeroU64,
    },
    /// The next request of the service, which gets the number `call`.
    Recv {
        service: NonZeroU64,
        call: NonZeroU64,
        timeout_ms: Option<u32>,
        deadline: Option<Time>,
    },
    /// The next value of the subscription.
    News {
        subscription: NonZeroU64,
        timeout_ms: Option<u32>,
        deadline: Option<Time>,
    },
}

impl Ask {
    /// Whether it takes something for the program, which only the wait on top
    /// may do. A request is sent at once and its reply taken so.
    fn receives(&self) -> bool {
        matches!(
            self,
            Self::Recv { .. } | Self::News { .. } | Self::Request { sent: Some(_), .. }
        )
    }

    /// The object whose close ends the wait.
    pub(crate) fn object(&self) -> Option<NonZeroU64> {
        match *self {
            Self::Recv { service, .. } => Some(service),
            Self::News { subscription, .. } => Some(subscription),
            _ => None,
        }
    }
}

/// What the runner delivers: 0, an `errno` of `ipc`, or [`BAD_VALUE`].
pub(crate) const OK: i32 = 0;
/// A name or an argument that `zeniba-core` refuses: `ValueError`.
pub(crate) const BAD_VALUE: i32 = -1;

pub(crate) fn code(error: Error) -> i32 {
    match error {
        Error::Invalid => BAD_VALUE,
        Error::Missing => 2,
        Error::Busy => 16,
        Error::PeerGone | Error::Stale => 104,
        Error::Timeout => 110,
        _ => 105,
    }
}

#[derive(Clone, Copy)]
struct Open<T> {
    number: NonZeroU64,
    id: T,
    closed: bool,
}

/// Whose value the inbox holds.
#[derive(Clone, Copy, PartialEq, Eq)]
enum From {
    Nobody,
    Service(NonZeroU64),
    Topic(NonZeroU64),
    Reply,
}

pub(crate) struct Peers {
    service: Option<Open<Token>>,
    subscriptions: [Option<Open<SubscriptionId>>; SUBSCRIPTIONS],
    calls: [Option<(NonZeroU64, RequestId)>; CALLS],
    /// The bytes that the next call sends.
    pub outbox: [u8; MESSAGE],
    pub outbox_len: usize,
    inbox: [u8; MESSAGE],
    inbox_len: usize,
    from: From,
}

impl Peers {
    pub(crate) const fn new() -> Self {
        Self {
            service: None,
            subscriptions: [None; SUBSCRIPTIONS],
            calls: [None; CALLS],
            outbox: [0; MESSAGE],
            outbox_len: 0,
            inbox: [0; MESSAGE],
            inbox_len: 0,
            from: From::Nobody,
        }
    }

    /// The value that came.
    pub(crate) fn inbox(&self) -> &[u8] {
        self.inbox.get(..self.inbox_len).unwrap_or_default()
    }

    /// The program has the value.
    pub(crate) fn taken(&mut self) {
        self.from = From::Nobody;
    }

    /// A handle of `ipc` was closed or collected.
    pub(crate) fn close(&mut self, number: NonZeroU64) {
        if let Some(service) = self.service.as_mut().filter(|s| s.number == number) {
            service.closed = true;
        }
        for entry in self.subscriptions.iter_mut().flatten() {
            entry.closed |= entry.number == number;
        }
        for entry in &mut self.calls {
            if entry.is_some_and(|(of, _)| of == number) {
                *entry = None;
            }
        }
    }

    /// Whether [`Self::tidy`] has something to do.
    pub(crate) fn untidy(&self) -> bool {
        self.service.is_some_and(|service| service.closed)
            || self
                .subscriptions
                .iter()
                .flatten()
                .any(|entry| entry.closed)
    }

    /// Gives up what has been closed.
    pub(crate) fn tidy(&mut self, ipc: &mut Ipc<'_>, process: ProcessId) -> WakeSet {
        let mut wake = WakeSet::EMPTY;
        if self.service.is_some_and(|service| service.closed) {
            wake = ipc.requests.unregister(process).unwrap_or(WakeSet::EMPTY);
            self.service = None;
        }
        for entry in &mut self.subscriptions {
            if let Some(closed) = entry.filter(|entry| entry.closed) {
                let _ = ipc.topics.unsubscribe(process, closed.id);
                *entry = None;
            }
        }
        wake
    }

    fn subscription(&self, number: NonZeroU64) -> Option<SubscriptionId> {
        let mut all = self.subscriptions.iter().flatten();
        all.find(|entry| entry.number == number && !entry.closed)
            .map(|entry| entry.id)
    }

    fn serves(&self, number: NonZeroU64) -> bool {
        self.service
            .is_some_and(|service| service.number == number && !service.closed)
    }

    /// Whether the watched object has something: `None` when it is over.
    pub(crate) fn ready(
        &self,
        ipc: &Ipc<'_>,
        process: ProcessId,
        now: Time,
        number: NonZeroU64,
    ) -> Option<bool> {
        if self.serves(number) {
            let held = self.from == From::Service(number);
            return Some(held || ipc.requests.waiting(process, now));
        }
        let id = self.subscription(number)?;
        let held = self.from == From::Topic(number);
        Some(held || ipc.topics.waiting(id).unwrap_or(false))
    }

    /// Does what `ask` says as far as it can now. `top` says whether the wait
    /// may receive. `Some` is the outcome, which ends the wait.
    #[allow(
        clippy::too_many_arguments,
        reason = "the parts of one step of the runner"
    )]
    pub(crate) fn serve(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        now: Time,
        ask: &mut Ask,
        timer: &mut Option<TimerId>,
        top: bool,
        wake: &mut WakeSet,
    ) -> Option<Outcome> {
        if ask.receives() && !top {
            return None;
        }
        let done = |result: Result<WakeSet, Error>, wake: &mut WakeSet| match result {
            Ok(woken) => {
                *wake = wake.union(woken);
                OK
            }
            Err(error) => code(error),
        };
        let outcome = match ask {
            Ask::Serve { number, name } => {
                let registered = ipc.requests.register(process, name.as_str());
                let result = registered.map(|token| {
                    self.service = Some(Open {
                        number: *number,
                        id: token,
                        closed: false,
                    });
                    WakeSet::EMPTY
                });
                done(result, wake)
            }
            Ask::Subscribe { number, name } => {
                let free = self.subscriptions.iter_mut().find(|entry| entry.is_none());
                let result = free.ok_or(Error::Limit).and_then(|free| {
                    let id = ipc.topics.subscribe(process, name.as_str())?;
                    *free = Some(Open {
                        number: *number,
                        id,
                        closed: false,
                    });
                    Ok(WakeSet::EMPTY)
                });
                done(result, wake)
            }
            Ask::Publish { name } => {
                let bytes = self.outbox.get(..self.outbox_len).unwrap_or_default();
                done(ipc.topics.publish(process, name.as_str(), bytes), wake)
            }
            Ask::Unpublish { name } => done(ipc.topics.withdraw(process, name.as_str()), wake),
            Ask::Reply { call } => {
                let mut all = self.calls.iter_mut();
                let entry = all.find(|entry| entry.is_some_and(|(of, _)| of == *call));
                let sent = entry.and_then(Option::take).and_then(|(_, request)| {
                    let bytes = self.outbox.get(..self.outbox_len).unwrap_or_default();
                    ipc.requests.reply(process, request, now, bytes).ok()
                });
                let replied = sent.is_some();
                *wake = wake.union(sent.unwrap_or(WakeSet::EMPTY));
                return Some(Outcome::Bool(replied));
            }
            Ask::Request {
                name,
                timeout_ms,
                sent: sent @ None,
            } => {
                let bytes = self.outbox.get(..self.outbox_len).unwrap_or_default();
                let target = Target::Name(name.as_str());
                let timeout = u64::from(*timeout_ms);
                match ipc.requests.request(process, target, bytes, now, timeout) {
                    Ok((request, woken)) => {
                        *sent = Some(request);
                        *wake = wake.union(woken);
                        return None;
                    }
                    Err(error) => code(error),
                }
            }
            Ask::Request {
                sent: Some(request),
                ..
            } => match ipc.requests.take_reply(process, *request, &mut self.inbox) {
                Ok(Some(Ok(length))) => {
                    self.inbox_len = length;
                    self.from = From::Reply;
                    OK
                }
                Ok(None) => return None,
                Ok(Some(Err(error))) | Err(error) => code(error),
            },
            Ask::Recv {
                service,
                call,
                timeout_ms,
                deadline,
            } => {
                let taken = match self.take_request(ipc, process, now, *service, *call) {
                    true => Some(OK),
                    false => wait(ipc, process, now, *timeout_ms, deadline, timer),
                };
                taken?
            }
            Ask::News {
                subscription,
                timeout_ms,
                deadline,
            } => {
                let taken = self.take_news(ipc, *subscription);
                match taken {
                    Some(outcome) => outcome,
                    None => wait(ipc, process, now, *timeout_ms, deadline, timer)?,
                }
            }
        };
        Some(Outcome::Code(outcome))
    }

    fn take_request(
        &mut self,
        ipc: &mut Ipc<'_>,
        process: ProcessId,
        now: Time,
        service: NonZeroU64,
        call: NonZeroU64,
    ) -> bool {
        // One that an earlier wait left, else the oldest that waits.
        let request = match self.from {
            From::Service(of) if of == service => {
                let all = self.calls.iter_mut().flatten();
                let held = all.max_by_key(|(number, _)| *number);
                if let Some(held) = held {
                    held.0 = call;
                }
                return true;
            }
            _ => ipc.requests.take(process, now, &mut self.inbox),
        };
        let Ok(Some((id, length))) = request else {
            return false;
        };
        self.inbox_len = length;
        self.from = From::Service(service);
        // The numbers grow, so the smallest is the oldest.
        let free = self
            .calls
            .iter_mut()
            .min_by_key(|entry| entry.map_or(0, |(number, _)| number.get()));
        if let Some(free) = free {
            *free = Some((call, id));
        }
        true
    }

    /// The outcome of a wait for the subscription, if it has one now.
    fn take_news(&mut self, ipc: &mut Ipc<'_>, number: NonZeroU64) -> Option<i32> {
        let id = self.subscription(number)?;
        if !ipc.topics.waiting(id).unwrap_or(false) {
            return (self.from == From::Topic(number)).then_some(OK);
        }
        match ipc.topics.take_of(id, &mut self.inbox) {
            Ok(Some(News::Value { length, .. })) => {
                self.inbox_len = length;
                self.from = From::Topic(number);
                Some(OK)
            }
            Ok(Some(News::PeerGone)) => Some(code(Error::PeerGone)),
            Ok(None) => None,
            Err(error) => Some(code(error)),
        }
    }
}

#[derive(Clone, Copy)]
pub(crate) enum Outcome {
    Code(i32),
    Bool(bool),
}

/// Nothing is there: `Timeout` when the time is over, else a timer for it.
fn wait(
    ipc: &mut Ipc<'_>,
    process: ProcessId,
    now: Time,
    timeout_ms: Option<u32>,
    deadline: &mut Option<Time>,
    timer: &mut Option<TimerId>,
) -> Option<i32> {
    let timeout = u64::from(timeout_ms?);
    let end = *deadline.get_or_insert(Time(now.0.saturating_add(timeout)));
    if now >= end {
        return Some(code(Error::Timeout));
    }
    if timer.is_none() {
        *timer = ipc.timers.once(process, now, end.0 - now.0).ok();
    }
    None
}

/// What an ended wait leaves in `ipc`.
pub(crate) fn abandon(ipc: &mut Ipc<'_>, process: ProcessId, ask: &Ask, timer: Option<TimerId>) {
    cancel(ipc, timer);
    if let Ask::Request {
        sent: Some(request),
        ..
    } = ask
    {
        let _ = ipc.requests.cancel(process, *request);
    }
}
