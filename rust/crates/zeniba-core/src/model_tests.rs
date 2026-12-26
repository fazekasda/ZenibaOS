//! Random calls on all structures, compared with a plain model. Ids of dead
//! processes and freed entries are kept and used again.

extern crate std;

use std::collections::VecDeque;
use std::vec::Vec;

use crate::pool::Kind;
use crate::*;

/// xorshift64, so that a failure repeats.
struct Random(u64);

impl Random {
    fn below(&mut self, limit: u64) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0 % limit
    }

    fn pick<T: Copy>(&mut self, items: &[T]) -> Option<T> {
        if items.is_empty() {
            return None;
        }
        items.get(self.below(items.len() as u64) as usize).copied()
    }
}

struct ModelTimer {
    id: TimerId,
    due: Option<u64>,
    period: u64,
    fired: Option<u64>,
}

#[derive(Default)]
struct Model {
    live: Vec<ProcessId>,
    /// Open operations and their results.
    ops: Vec<(OpId, Option<Completion>)>,
    timers: Vec<ModelTimer>,
    events: Vec<(ProcessId, VecDeque<Event>, u32)>,
}

#[test]
fn random_calls_agree_with_the_model() {
    for seed in 1..=64 {
        run(seed * 0x9e37_79b9_7f4a_7c15);
    }
}

fn run(seed: u64) {
    let mut random = Random(seed);
    let mut generations = Generations::new();
    let mut operations = Operations::new();
    let mut timers = Timers::new();
    let mut events = Events::new();
    let mut model = Model::default();
    let mut processes = Vec::new();
    let mut op_ids = Vec::new();
    let mut timer_ids = Vec::new();
    let mut now = 0;

    for step in 0..4000_u32 {
        let slot = random.pick(&Slot::ALL).unwrap();
        let current = model.live.iter().copied().find(|p| p.slot() == slot);
        // Mostly a live process, sometimes one from the past.
        let process = match current {
            Some(process) if random.below(4) != 0 => process,
            _ => match random.pick(&processes) {
                Some(process) => process,
                None => {
                    let process = generations.issue(slot);
                    processes.push(process);
                    process
                }
            },
        };
        let alive = model.live.contains(&process);
        match random.below(13) {
            0 => {
                if current.is_none() {
                    let process = generations.issue(slot);
                    processes.push(process);
                    assert_eq!(operations.start(process), Ok(()));
                    assert_eq!(timers.start(process), Ok(()));
                    assert_eq!(events.start(process), Ok(()));
                    model.live.push(process);
                    model.events.push((process, VecDeque::new(), 0));
                }
            }
            1 => {
                if random.below(4) != 0 {
                    continue;
                }
                let expected = if alive { Ok(()) } else { Err(Error::Stale) };
                let accepted: Vec<Completion> = model
                    .ops
                    .iter()
                    .filter(|(id, _)| id.process() == process)
                    .filter_map(|(_, result)| *result)
                    .collect();
                match operations.close_all(process) {
                    Ok(returned) => {
                        assert!(alive);
                        // Each result carries its own step number.
                        assert_eq!(returned.iter().flatten().count(), accepted.len());
                        for result in accepted {
                            assert!(returned.contains(&Some(result)));
                        }
                    }
                    Err(error) => assert_eq!(Err(error), expected),
                }
                assert_eq!(timers.close_all(process), expected);
                assert_eq!(events.close_all(process), expected);
                model.live.retain(|p| *p != process);
                model.ops.retain(|(id, _)| id.process() != process);
                model.timers.retain(|t| t.id.process() != process);
                model.events.retain(|(p, ..)| *p != process);
            }
            2 => {
                let held = model
                    .ops
                    .iter()
                    .filter(|(id, _)| id.process() == process)
                    .count();
                let opened = operations.open(process);
                if !alive {
                    assert_eq!(opened, Err(Error::Stale));
                } else if held == OPERATIONS {
                    assert_eq!(opened, Err(Error::Limit));
                } else {
                    let id = opened.unwrap();
                    assert!(!op_ids.contains(&id));
                    op_ids.push(id);
                    model.ops.push((id, None));
                }
            }
            3 => {
                let Some(id) = random.pick(&op_ids) else {
                    continue;
                };
                let result = Completion {
                    status: Ok(()),
                    words: [step, 0],
                };
                let got = operations.complete(id, result);
                match model.ops.iter_mut().find(|(open, _)| *open == id) {
                    Some((_, state @ None)) => {
                        assert_eq!(got, Ok(WakeSet::of(id.process().slot())));
                        *state = Some(result);
                    }
                    _ => assert_eq!(got, Err(Error::Stale)),
                }
            }
            4 => {
                let Some(id) = random.pick(&op_ids) else {
                    continue;
                };
                let found = model.ops.iter().position(|(open, _)| *open == id);
                let cancel = random.below(2) == 0;
                let got = if cancel {
                    operations.cancel(id)
                } else {
                    operations.take(id)
                };
                match found {
                    Some(at) => {
                        let result = model.ops[at].1;
                        assert_eq!(got, Ok(result));
                        if cancel || result.is_some() {
                            model.ops.remove(at);
                        }
                    }
                    None => assert_eq!(got, Err(Error::Stale)),
                }
            }
            5 | 6 => {
                let period = if random.below(2) == 0 {
                    0
                } else {
                    1 + random.below(20)
                };
                let delay = if period == 0 {
                    random.below(50)
                } else {
                    period
                };
                let held = model
                    .timers
                    .iter()
                    .filter(|t| t.id.process() == process)
                    .count();
                let made = if period == 0 {
                    timers.once(process, Time(now), delay)
                } else {
                    timers.every(process, Time(now), period)
                };
                if !alive {
                    assert_eq!(made, Err(Error::Stale));
                } else if held == TIMERS {
                    assert_eq!(made, Err(Error::Limit));
                } else {
                    let id = made.unwrap();
                    assert!(!timer_ids.contains(&id));
                    timer_ids.push(id);
                    model.timers.push(ModelTimer {
                        id,
                        due: Some(now + delay),
                        period,
                        fired: None,
                    });
                }
            }
            7 => {
                let Some(id) = random.pick(&timer_ids) else {
                    continue;
                };
                let found = model.timers.iter().position(|t| t.id == id);
                let got = timers.cancel(id);
                match found {
                    Some(at) => {
                        assert_eq!(got, Ok(()));
                        model.timers.remove(at);
                    }
                    None => assert_eq!(got, Err(Error::Stale)),
                }
            }
            8 => {
                now += random.below(40);
                let mut wake = WakeSet::EMPTY;
                for timer in &mut model.timers {
                    let Some(mut due) = timer.due.filter(|due| *due <= now) else {
                        continue;
                    };
                    wake.insert(timer.id.process().slot());
                    timer.fired.get_or_insert(due);
                    if timer.period == 0 {
                        timer.due = None;
                    } else {
                        while due <= now {
                            due += timer.period;
                        }
                        timer.due = Some(due);
                    }
                }
                assert_eq!(timers.expire(Time(now)), wake);
            }
            9 => {
                let got = timers.take_fired(process);
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                let oldest = model
                    .timers
                    .iter()
                    .filter(|t| t.id.process() == process)
                    .filter_map(|t| t.fired)
                    .min();
                let Some(id) = got.unwrap() else {
                    assert_eq!(oldest, None);
                    continue;
                };
                let at = model.timers.iter().position(|t| t.id == id).unwrap();
                assert_eq!(id.process(), process);
                assert_eq!(model.timers[at].fired, oldest);
                model.timers[at].fired = None;
                if model.timers[at].due.is_none() {
                    model.timers.remove(at);
                }
            }
            10 | 11 => {
                let event = Event { kind: 2, arg: step };
                let got = events.post(process, event);
                match model.events.iter_mut().find(|(p, ..)| *p == process) {
                    Some((_, queue, dropped)) if queue.len() == EVENTS => {
                        assert_eq!(got, Err(Error::Busy));
                        *dropped += 1;
                        assert_eq!(events.dropped(process), Ok(*dropped));
                    }
                    Some((_, queue, _)) => {
                        assert_eq!(got, Ok(WakeSet::of(process.slot())));
                        queue.push_back(event);
                    }
                    None => assert_eq!(got, Err(Error::Stale)),
                }
            }
            _ => {
                let got = events.take(process);
                match model.events.iter_mut().find(|(p, ..)| *p == process) {
                    Some((_, queue, _)) => assert_eq!(got, Ok(queue.pop_front())),
                    None => assert_eq!(got, Err(Error::Stale)),
                }
            }
        }
        let next = model.timers.iter().filter_map(|t| t.due).min();
        assert_eq!(timers.next_deadline(), next.map(Time));
    }
}

struct ModelRequest {
    id: RequestId,
    server: ProcessId,
    deadline: u64,
    /// `None` until the server takes it.
    taken: bool,
    /// The reply's value and length, or the failure.
    ending: Option<Result<(u8, usize), Error>>,
}

#[derive(Default)]
struct RequestModel {
    live: Vec<ProcessId>,
    /// Registrations and their names.
    services: Vec<(Token, ProcessId, &'static str)>,
    /// Oldest first.
    requests: Vec<ModelRequest>,
}

impl RequestModel {
    /// Ends the pending requests that match and returns who to wake.
    fn end(&mut self, error: Error, which: impl Fn(&ModelRequest) -> bool) -> WakeSet {
        let mut wake = WakeSet::EMPTY;
        for request in &mut self.requests {
            if request.ending.is_none() && which(request) {
                request.ending = Some(Err(error));
                wake.insert(request.id.client().slot());
            }
        }
        wake
    }

    fn find(&self, id: RequestId) -> Option<usize> {
        self.requests.iter().position(|request| request.id == id)
    }
}

#[test]
fn random_requests_agree_with_the_model() {
    for seed in 1..=64 {
        run_requests(seed * 0x9e37_79b9_7f4a_7c15);
    }
}

fn run_requests(seed: u64) {
    let mut random = Random(seed);
    let mut generations = Generations::new();
    let mut values = [[0xee; MESSAGE]; PROCESSES * OPEN_REQUESTS];
    let mut requests = Requests::new(&mut values);
    let mut model = RequestModel::default();
    let mut processes = Vec::new();
    let mut tokens = Vec::new();
    let mut ids: Vec<(RequestId, u8, usize)> = Vec::new();
    let mut into = [0; MESSAGE];
    let mut now = 0;

    for step in 0..6000_u32 {
        let slot = random.pick(&Slot::ALL).unwrap();
        let current = model.live.iter().copied().find(|p| p.slot() == slot);
        let process = match current {
            Some(process) if random.below(8) != 0 => process,
            _ => match random.pick(&processes) {
                Some(process) => process,
                None => {
                    let process = generations.issue(slot);
                    processes.push(process);
                    process
                }
            },
        };
        let alive = model.live.contains(&process);
        let name = random.pick(&["a", "b", "c"]).unwrap();
        let value = step as u8;
        let length = 1 + random.below(MESSAGE as u64) as usize;
        match random.below(16) {
            0 => {
                if current.is_none() {
                    let process = generations.issue(slot);
                    processes.push(process);
                    assert_eq!(requests.start(process), Ok(()));
                    model.live.push(process);
                }
            }
            1 => {
                if random.below(4) != 0 {
                    continue;
                }
                let got = requests.close_all(process);
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                model.live.retain(|p| *p != process);
                model.services.retain(|(_, owner, _)| *owner != process);
                model.requests.retain(|r| r.id.client() != process);
                let wake = model.end(Error::PeerGone, |r| r.server == process);
                assert_eq!(got, Ok(wake));
            }
            2 => {
                let got = requests.register(process, name);
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                } else if model.services.iter().any(|(_, owner, _)| *owner == process) {
                    assert_eq!(got, Err(Error::Invalid));
                } else if model.services.iter().any(|(.., held)| *held == name) {
                    assert_eq!(got, Err(Error::Busy));
                } else {
                    let token = got.unwrap();
                    assert!(!tokens.contains(&token));
                    tokens.push(token);
                    model.services.push((token, process, name));
                }
            }
            3 => {
                if random.below(3) != 0 {
                    continue;
                }
                let got = requests.unregister(process);
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                } else if !model.services.iter().any(|(_, owner, _)| *owner == process) {
                    assert_eq!(got, Err(Error::Missing));
                } else {
                    model.services.retain(|(_, owner, _)| *owner != process);
                    let wake = model.end(Error::PeerGone, |r| r.server == process);
                    assert_eq!(got, Ok(wake));
                }
            }
            4..=6 => {
                let by_token = random.pick(&tokens).filter(|_| random.below(2) == 0);
                let target = by_token.map_or(Target::Name(name), Target::Token);
                let server = model
                    .services
                    .iter()
                    .find(|(token, _, held)| match by_token {
                        Some(wanted) => *token == wanted,
                        None => *held == name,
                    })
                    .map(|(_, owner, _)| *owner);
                let timeout = 1 + random.below(100);
                let bytes = [value; MESSAGE];
                let got = requests.request(process, target, &bytes[..length], Time(now), timeout);
                let held = model
                    .requests
                    .iter()
                    .filter(|r| r.id.client() == process)
                    .count();
                let Some(server) = server.filter(|_| alive) else {
                    let error = if alive { Error::Missing } else { Error::Stale };
                    assert_eq!(got, Err(error));
                    continue;
                };
                let waiting = model
                    .requests
                    .iter()
                    .filter(|r| r.server == server && !r.taken && r.ending.is_none())
                    .count();
                if held == OPEN_REQUESTS {
                    assert_eq!(got, Err(Error::Limit));
                } else if waiting >= QUEUE_DEPTH {
                    assert_eq!(got, Err(Error::Busy));
                } else {
                    let (id, wake) = got.unwrap();
                    assert_eq!(wake, WakeSet::of(server.slot()));
                    assert!(!ids.iter().any(|(old, ..)| *old == id));
                    ids.push((id, value, length));
                    model.requests.push(ModelRequest {
                        id,
                        server,
                        deadline: now + timeout,
                        taken: false,
                        ending: None,
                    });
                }
            }
            7 | 8 => {
                let got = requests.take(process, Time(now), &mut into);
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                let oldest = model.requests.iter_mut().find(|r| {
                    r.server == process && !r.taken && r.ending.is_none() && r.deadline > now
                });
                let Some(request) = oldest else {
                    assert_eq!(got, Ok(None));
                    continue;
                };
                request.taken = true;
                let id = request.id;
                let (_, sent, length) = *ids.iter().find(|(old, ..)| *old == id).unwrap();
                assert_eq!(got, Ok(Some((id, length))));
                assert!(into[..length].iter().all(|byte| *byte == sent));
            }
            9 | 10 => {
                let Some((id, ..)) = random.pick(&ids) else {
                    continue;
                };
                // Mostly the one that owes the reply.
                let server = model
                    .find(id)
                    .map(|at| model.requests[at].server)
                    .filter(|_| random.below(4) != 0)
                    .unwrap_or(process);
                let bytes = [value; MESSAGE];
                let got = requests.reply(server, id, Time(now), &bytes[..length]);
                let open = model.find(id).filter(|at| {
                    let request = &model.requests[*at];
                    request.server == server && request.taken && request.ending.is_none()
                });
                match open.filter(|_| model.live.contains(&server)) {
                    Some(at) if model.requests[at].deadline <= now => {
                        assert_eq!(got, Err(Error::Timeout));
                    }
                    Some(at) => {
                        assert_eq!(got, Ok(WakeSet::of(id.client().slot())));
                        model.requests[at].ending = Some(Ok((value, length)));
                    }
                    None => assert_eq!(got, Err(Error::Stale)),
                }
            }
            11 | 12 => {
                let Some((id, ..)) = random.pick(&ids) else {
                    continue;
                };
                // Mostly the client, sometimes someone else.
                let caller = if random.below(4) != 0 {
                    id.client()
                } else {
                    process
                };
                let got = requests.take_reply(caller, id, &mut into);
                let Some(at) = model.find(id).filter(|_| caller == id.client()) else {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                };
                let ending = model.requests[at].ending;
                assert_eq!(got, Ok(ending.map(|e| e.map(|(_, length)| length))));
                if let Some(ending) = ending {
                    if let Ok((value, length)) = ending {
                        assert!(into[..length].iter().all(|byte| *byte == value));
                    }
                    model.requests.remove(at);
                }
            }
            13 => {
                let Some((id, ..)) = random.pick(&ids) else {
                    continue;
                };
                let caller = if random.below(4) != 0 {
                    id.client()
                } else {
                    process
                };
                let got = requests.cancel(caller, id);
                match model.find(id).filter(|_| caller == id.client()) {
                    Some(at) => {
                        assert_eq!(got, Ok(()));
                        model.requests.remove(at);
                    }
                    None => assert_eq!(got, Err(Error::Stale)),
                }
            }
            // Time passes, and `expire` does not always follow at once.
            14 => now += random.below(40),
            _ => {
                let wake = model.end(Error::Timeout, |r| r.deadline <= now);
                assert_eq!(requests.expire(Time(now)), wake);
            }
        }
        let next = model
            .requests
            .iter()
            .filter(|r| r.ending.is_none())
            .map(|r| r.deadline)
            .min();
        assert_eq!(requests.next_deadline(), next.map(Time));
    }
}

struct ModelTopic {
    owner: ProcessId,
    name: &'static str,
    sequence: u64,
    value: u8,
    length: usize,
}

struct ModelSubscription {
    id: SubscriptionId,
    name: &'static str,
    seen: u64,
    lost: bool,
    turn: u64,
}

#[derive(Default)]
struct TopicModel {
    live: Vec<ProcessId>,
    topics: Vec<ModelTopic>,
    subscriptions: Vec<ModelSubscription>,
    /// Turns given so far. One count for all keeps each process's order.
    turns: u64,
}

impl TopicModel {
    /// Marks the subscribers of the name as told of a loss if `lost`, and
    /// returns who to wake.
    fn touch(&mut self, name: &str, lost: bool) -> WakeSet {
        let mut wake = WakeSet::EMPTY;
        for subscription in &mut self.subscriptions {
            if subscription.name == name {
                if lost {
                    subscription.seen = 0;
                    subscription.lost = true;
                }
                wake.insert(subscription.id.process().slot());
            }
        }
        wake
    }

    fn turn(&mut self) -> u64 {
        self.turns += 1;
        self.turns
    }
}

#[test]
fn random_topics_agree_with_the_model() {
    for seed in 1..=64 {
        run_topics(seed * 0x9e37_79b9_7f4a_7c15);
    }
}

fn run_topics(seed: u64) {
    let mut random = Random(seed);
    let mut generations = Generations::new();
    let mut values = [[0; TOPIC_VALUE]; TOPICS];
    let mut topics = Topics::new(&mut values);
    let mut model = TopicModel::default();
    let mut processes = Vec::new();
    let mut ids = Vec::new();
    let mut into = [0; TOPIC_VALUE];

    for step in 0..6000_u32 {
        let slot = random.pick(&Slot::ALL).unwrap();
        let current = model.live.iter().copied().find(|p| p.slot() == slot);
        let process = match current {
            Some(process) if random.below(8) != 0 => process,
            _ => match random.pick(&processes) {
                Some(process) => process,
                None => {
                    let process = generations.issue(slot);
                    processes.push(process);
                    process
                }
            },
        };
        let alive = model.live.contains(&process);
        // More names than one publisher may hold.
        let name = random
            .pick(&["a", "b", "c", "d", "e", "f", "g", "h", "i", "j"])
            .unwrap();
        let value = step as u8;
        match random.below(10) {
            0 => {
                if current.is_none() {
                    let process = generations.issue(slot);
                    processes.push(process);
                    assert_eq!(topics.start(process), Ok(()));
                    model.live.push(process);
                }
            }
            1 => {
                if random.below(8) != 0 {
                    continue;
                }
                let got = topics.close_all(process);
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                model.live.retain(|p| *p != process);
                model.subscriptions.retain(|s| s.id.process() != process);
                let published: Vec<&str> = model
                    .topics
                    .iter()
                    .filter(|t| t.owner == process)
                    .map(|t| t.name)
                    .collect();
                model.topics.retain(|t| t.owner != process);
                let mut expected = WakeSet::EMPTY;
                for name in published {
                    let woken = model.touch(name, true);
                    for slot in Slot::ALL {
                        if woken.contains(slot) {
                            expected.insert(slot);
                        }
                    }
                }
                assert_eq!(got, Ok(expected));
            }
            2..=4 => {
                let length = random.below(TOPIC_VALUE as u64 + 1) as usize;
                let bytes = [value; TOPIC_VALUE];
                let got = topics.publish(process, name, &bytes[..length]);
                let held = model.topics.iter().filter(|t| t.owner == process).count();
                let found = model.topics.iter().position(|t| t.name == name);
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                match found {
                    Some(at) if model.topics[at].owner != process => {
                        assert_eq!(got, Err(Error::Busy));
                        continue;
                    }
                    Some(at) => {
                        let topic = &mut model.topics[at];
                        topic.sequence += 1;
                        topic.value = value;
                        topic.length = length;
                    }
                    None if held == TOPICS_PER_PUBLISHER => {
                        assert_eq!(got, Err(Error::Limit));
                        continue;
                    }
                    None => model.topics.push(ModelTopic {
                        owner: process,
                        name,
                        sequence: 1,
                        value,
                        length,
                    }),
                }
                assert_eq!(got, Ok(model.touch(name, false)));
            }
            5 => {
                if random.below(3) != 0 {
                    continue;
                }
                let got = topics.withdraw(process, name);
                let found = model
                    .topics
                    .iter()
                    .position(|t| t.name == name && t.owner == process);
                match found {
                    Some(at) => {
                        model.topics.remove(at);
                        assert_eq!(got, Ok(model.touch(name, true)));
                    }
                    None => {
                        let error = if alive { Error::Missing } else { Error::Stale };
                        assert_eq!(got, Err(error));
                    }
                }
            }
            6 => {
                let got = topics.subscribe(process, name);
                let held = model
                    .subscriptions
                    .iter()
                    .filter(|s| s.id.process() == process)
                    .count();
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                } else if held == SUBSCRIPTIONS {
                    assert_eq!(got, Err(Error::Limit));
                } else {
                    let id = got.unwrap();
                    assert!(!ids.contains(&id));
                    ids.push(id);
                    let turn = model.turn();
                    model.subscriptions.push(ModelSubscription {
                        id,
                        name,
                        seen: 0,
                        lost: false,
                        turn,
                    });
                }
            }
            7 => {
                let Some(id) = random.pick(&ids) else {
                    continue;
                };
                // Mostly the owner, sometimes someone else.
                let caller = if random.below(4) != 0 {
                    id.process()
                } else {
                    process
                };
                let got = topics.unsubscribe(caller, id);
                let found = model.subscriptions.iter().position(|s| s.id == id);
                match found.filter(|_| caller == id.process()) {
                    Some(at) => {
                        assert_eq!(got, Ok(()));
                        model.subscriptions.remove(at);
                    }
                    None => assert_eq!(got, Err(Error::Stale)),
                }
            }
            _ => {
                let got = topics.take(process, &mut into);
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                let turn = model.turn();
                let held = &model.topics;
                let next = model
                    .subscriptions
                    .iter_mut()
                    .filter(|s| s.id.process() == process)
                    .filter(|s| {
                        s.lost
                            || held
                                .iter()
                                .any(|t| t.name == s.name && t.sequence != s.seen)
                    })
                    .min_by_key(|s| s.turn);
                let Some(subscription) = next else {
                    assert_eq!(got, Ok(None));
                    continue;
                };
                subscription.turn = turn;
                let id = subscription.id;
                if subscription.lost {
                    subscription.lost = false;
                    assert_eq!(got, Ok(Some((id, News::PeerGone))));
                    continue;
                }
                let topic = held.iter().find(|t| t.name == subscription.name).unwrap();
                subscription.seen = topic.sequence;
                let news = News::Value {
                    length: topic.length,
                    sequence: topic.sequence,
                };
                assert_eq!(got, Ok(Some((id, news))));
                assert!(into[..topic.length].iter().all(|b| *b == topic.value));
            }
        }
    }
}

/// One end of a stream as the model sees it.
#[derive(Clone, Copy, PartialEq)]
enum ModelSide {
    Offered(ProcessId),
    Held(ProcessId, StreamId),
    Closed,
    Gone,
}

impl ModelSide {
    fn offered(self) -> bool {
        matches!(self, Self::Offered(_))
    }

    fn is(self, process: ProcessId) -> bool {
        matches!(self, Self::Offered(p) | Self::Held(p, _) if p == process)
    }

    fn wake(self, wake: &mut WakeSet) {
        if let Self::Held(process, _) = self {
            wake.insert(process.slot());
        }
    }
}

struct ModelStream {
    handle: [u8; codec::HANDLE],
    creator: ProcessId,
    /// The id that the creator got.
    made: StreamId,
    writer: ModelSide,
    reader: ModelSide,
    capacity: usize,
    waiting: VecDeque<u8>,
    written: usize,
    /// Where the bytes of this stream start in the pattern.
    seed: usize,
}

impl ModelStream {
    fn end_writer(&mut self, how: ModelSide, wake: &mut WakeSet) {
        self.writer = how;
        if self.waiting.is_empty() {
            self.reader.wake(wake);
        }
    }

    fn end_reader(&mut self, wake: &mut WakeSet) {
        if self.waiting.len() == self.capacity {
            self.writer.wake(wake);
        }
        self.reader = ModelSide::Gone;
        self.waiting.clear();
    }

    fn finished(&self) -> bool {
        self.reader == ModelSide::Gone && !matches!(self.writer, ModelSide::Held(..))
    }

    fn counts_for(&self, process: ProcessId) -> bool {
        matches!(self.writer, ModelSide::Held(p, _) if p == process)
            || matches!(self.reader, ModelSide::Held(p, _) if p == process)
            || (self.creator == process && (self.writer.offered() || self.reader.offered()))
    }

    /// Pages that the stream takes from the pool.
    fn pages(&self) -> usize {
        if self.reader == ModelSide::Gone {
            0
        } else {
            self.capacity / PAGE
        }
    }
}

/// Bytes with a prime period, so that two pages of a block differ, and so do
/// two blocks with other seeds.
fn pattern(seed: usize, at: usize) -> u8 {
    ((seed + at) % 251) as u8
}

/// Takes every page of the pool in one block, which shows that the free list
/// is whole, and leaves the pool as it was.
fn whole_pool_works(pool: &mut Pool<'_>, pages: usize, process: ProcessId) {
    let block = pool
        .allocate(process, Kind::Buffer, pages * PAGE)
        .unwrap_or_else(|error| panic!("no whole pool: {error:?}"));
    let bytes: Vec<u8> = (0..pages * PAGE).map(|at| pattern(0, at)).collect();
    assert_eq!(pool.write(&block, 0, &bytes), bytes.len());
    let mut into = std::vec![0; bytes.len()];
    assert_eq!(pool.read(&block, 0, &mut into), bytes.len());
    assert!(into == bytes);
    pool.free(block);
}

/// Mostly one that is still open, else any.
fn mostly<T: Copy>(random: &mut Random, all: &[T], open: impl Fn(T) -> bool) -> Option<T> {
    let live: Vec<T> = all.iter().copied().filter(|item| open(*item)).collect();
    if random.below(8) != 0 && !live.is_empty() {
        random.pick(&live)
    } else {
        random.pick(all)
    }
}

/// How often the states that matter were reached.
#[derive(Default)]
struct Reached {
    full: u32,
    empty: u32,
    wrapped: u32,
    writer_woken: u32,
    withdrawn: u32,
}

/// Pages of the pool in the stream test, fewer than the streams may take.
const STREAM_PAGES: usize = 160;

/// The stream of an open end, and whether it is the writing one.
fn open_end(streams: &[ModelStream], id: StreamId) -> Option<(usize, bool)> {
    streams.iter().enumerate().find_map(|(at, stream)| {
        let is = |side| side == ModelSide::Held(id.process(), id);
        (is(stream.writer) || is(stream.reader)).then(|| (at, is(stream.writer)))
    })
}

#[test]
fn random_streams_agree_with_the_model() {
    let mut memory = std::vec![0; STREAM_PAGES * PAGE];
    let mut reached = Reached::default();
    for seed in 1..=64 {
        run_streams(seed * 0x9e37_79b9_7f4a_7c15, &mut memory, &mut reached);
    }
    assert!(reached.full > 0 && reached.empty > 0 && reached.wrapped > 0);
    assert!(reached.writer_woken > 0 && reached.withdrawn > 0);
}

fn run_streams(seed: u64, memory: &mut [u8], reached: &mut Reached) {
    let mut random = Random(seed);
    let mut generations = Generations::new();
    let mut pool = Pool::new(memory);
    let mut streams = Streams::new();
    let mut live: Vec<ProcessId> = Vec::new();
    let mut model: Vec<ModelStream> = Vec::new();
    let mut processes = Vec::new();
    let mut handles = Vec::new();
    let mut ids = Vec::new();

    for _ in 0..6000 {
        let slot = random.pick(&Slot::ALL).unwrap();
        let current = live.iter().copied().find(|p| p.slot() == slot);
        let process = match current {
            Some(process) if random.below(8) != 0 => process,
            _ => match random.pick(&processes) {
                Some(process) => process,
                None => {
                    let process = generations.issue(slot);
                    processes.push(process);
                    process
                }
            },
        };
        let alive = live.contains(&process);
        match random.below(13) {
            0 => {
                if current.is_none() {
                    let process = generations.issue(slot);
                    processes.push(process);
                    assert_eq!(streams.start(process), Ok(()));
                    live.push(process);
                }
            }
            1 => {
                if random.below(32) != 0 {
                    continue;
                }
                let got = streams.close_all(&mut pool, process);
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                live.retain(|p| *p != process);
                let mut wake = WakeSet::EMPTY;
                model.retain_mut(|stream| {
                    let offer_out = stream.writer.offered() || stream.reader.offered();
                    if stream.creator == process && offer_out {
                        return false;
                    }
                    if stream.writer.is(process) {
                        stream.end_writer(ModelSide::Gone, &mut wake);
                    }
                    if stream.reader.is(process) {
                        stream.end_reader(&mut wake);
                    }
                    !stream.finished()
                });
                assert_eq!(got, Ok(wake));
            }
            2 | 3 => {
                let peer = mostly(&mut random, &processes, |p| live.contains(&p)).unwrap();
                let own = random
                    .pick(&[StreamEnd::Writer, StreamEnd::Reader])
                    .unwrap();
                // Mostly small, so that streams fill up.
                let sizes = [100, STREAM_MIN, STREAM_MIN, STREAM_MIN + 1, STREAM_MAX];
                let bytes = random.pick(&sizes).unwrap();
                let got = streams.create(&mut pool, process, own, bytes, peer);
                let held = model.iter().filter(|s| s.counts_for(process)).count();
                let taken: usize = model.iter().map(ModelStream::pages).sum();
                let capacity = bytes.next_multiple_of(PAGE);
                let refused = if !alive {
                    Some(Error::Stale)
                } else if peer == process || bytes < STREAM_MIN {
                    Some(Error::Invalid)
                } else if !live.contains(&peer) {
                    Some(Error::PeerGone)
                } else if held == STREAM_ENDS {
                    Some(Error::Limit)
                } else if taken + capacity / PAGE > STREAM_PAGES {
                    Some(Error::Busy)
                } else {
                    None
                };
                if let Some(error) = refused {
                    assert_eq!(got, Err(error));
                    continue;
                }
                let (id, handle) = got.unwrap();
                assert!(!ids.contains(&id) && !handles.contains(&handle));
                ids.push(id);
                handles.push(handle);
                let mine = ModelSide::Held(process, id);
                let theirs = ModelSide::Offered(peer);
                let (writer, reader) = match own {
                    StreamEnd::Writer => (mine, theirs),
                    StreamEnd::Reader => (theirs, mine),
                };
                model.push(ModelStream {
                    handle,
                    creator: process,
                    made: id,
                    writer,
                    reader,
                    capacity,
                    waiting: VecDeque::new(),
                    written: 0,
                    seed: 37 * handles.len(),
                });
            }
            4 => {
                let waits = |handle| {
                    model
                        .iter()
                        .any(|s| s.handle == handle && (s.writer.offered() || s.reader.offered()))
                };
                let Some(handle) = mostly(&mut random, &handles, waits) else {
                    continue;
                };
                let found = model.iter().position(|s| s.handle == handle);
                // Mostly the one that the offer names.
                let named = found.and_then(|at| {
                    [model[at].writer, model[at].reader]
                        .into_iter()
                        .find_map(|side| match side {
                            ModelSide::Offered(p) => Some(p),
                            _ => None,
                        })
                });
                let caller = named.filter(|_| random.below(4) != 0).unwrap_or(process);
                let got = streams.accept(caller, &handle);
                if !live.contains(&caller) {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                let offered = ModelSide::Offered(caller);
                let Some(at) = found.filter(|at| {
                    let stream = &model[*at];
                    stream.writer == offered || stream.reader == offered
                }) else {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                };
                if model.iter().filter(|s| s.counts_for(caller)).count() == STREAM_ENDS {
                    assert_eq!(got, Err(Error::Limit));
                    continue;
                }
                let (id, end) = got.unwrap();
                assert!(!ids.contains(&id));
                ids.push(id);
                if model[at].writer == offered {
                    assert_eq!(end, StreamEnd::Writer);
                    model[at].writer = ModelSide::Held(caller, id);
                } else {
                    assert_eq!(end, StreamEnd::Reader);
                    model[at].reader = ModelSide::Held(caller, id);
                }
            }
            5..=7 => {
                let writes = |id| open_end(&model, id).is_some_and(|(_, writes)| writes);
                let Some(id) = mostly(&mut random, &ids, writes) else {
                    continue;
                };
                let found = open_end(&model, id);
                let (seed, start) =
                    found.map_or((0, 0), |(at, _)| (model[at].seed, model[at].written));
                let length = random.below(1500) as usize;
                let bytes: Vec<u8> = (start..start + length)
                    .map(|at| pattern(seed, at))
                    .collect();
                let got = streams.write(&mut pool, id, &bytes);
                let Some((at, writes)) = found else {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                };
                let stream = &mut model[at];
                if !writes {
                    assert_eq!(got, Err(Error::Invalid));
                } else if stream.reader == ModelSide::Gone {
                    assert_eq!(got, Err(Error::PeerGone));
                } else {
                    let room = stream.capacity - stream.waiting.len();
                    let count = length.min(room).min(STREAM_COPY);
                    if count == 0 && length > 0 {
                        assert_eq!(got, Err(Error::Busy));
                        reached.full += 1;
                        continue;
                    }
                    let mut wake = WakeSet::EMPTY;
                    if count > 0 && stream.waiting.is_empty() {
                        stream.reader.wake(&mut wake);
                    }
                    assert_eq!(got, Ok((count, wake)));
                    stream.waiting.extend(&bytes[..count]);
                    stream.written += count;
                    reached.wrapped += u32::from(stream.written > stream.capacity);
                }
            }
            8 | 9 => {
                let reads = |id| open_end(&model, id).is_some_and(|(_, writes)| !writes);
                let Some(id) = mostly(&mut random, &ids, reads) else {
                    continue;
                };
                let mut into = [0; 200];
                let length = random.below(200) as usize;
                let got = streams.read(&pool, id, &mut into[..length]);
                let Some((at, writes)) = open_end(&model, id) else {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                };
                let stream = &mut model[at];
                if writes || length == 0 {
                    assert_eq!(got, Err(Error::Invalid));
                } else if stream.waiting.is_empty() {
                    let expected = match stream.writer {
                        ModelSide::Closed => Ok((0, WakeSet::EMPTY)),
                        ModelSide::Gone => Err(Error::PeerGone),
                        _ => Err(Error::Busy),
                    };
                    assert_eq!(got, expected);
                    reached.empty += u32::from(expected == Err(Error::Busy));
                } else {
                    let count = length.min(stream.waiting.len()).min(STREAM_COPY);
                    let mut wake = WakeSet::EMPTY;
                    if stream.waiting.len() == stream.capacity {
                        stream.writer.wake(&mut wake);
                        reached.writer_woken += u32::from(!wake.is_empty());
                    }
                    assert_eq!(got, Ok((count, wake)));
                    assert!(
                        stream
                            .waiting
                            .drain(..count)
                            .eq(into[..count].iter().copied())
                    );
                }
            }
            10 => {
                if random.below(4) != 0 {
                    continue;
                }
                let Some(id) = random.pick(&ids) else {
                    continue;
                };
                let got = streams.withdraw(&mut pool, id);
                // Only the id that the creator got works, also after it closed
                // its writing end.
                let found = model.iter().position(|s| s.made == id);
                if !live.contains(&id.process()) {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                let Some(at) = found else {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                };
                if model[at].writer.offered() || model[at].reader.offered() {
                    assert_eq!(got, Ok(()));
                    model.remove(at);
                    reached.withdrawn += 1;
                } else {
                    assert_eq!(got, Err(Error::Busy));
                }
            }
            _ => {
                if random.below(8) != 0 {
                    continue;
                }
                let Some(id) = mostly(&mut random, &ids, |id| open_end(&model, id).is_some())
                else {
                    continue;
                };
                let got = streams.close(&mut pool, id);
                let Some((at, writes)) = open_end(&model, id) else {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                };
                let mut wake = WakeSet::EMPTY;
                if writes {
                    model[at].end_writer(ModelSide::Closed, &mut wake);
                } else {
                    model[at].end_reader(&mut wake);
                }
                if model[at].finished() {
                    model.remove(at);
                }
                assert_eq!(got, Ok(wake));
            }
        }
        let taken: usize = model.iter().map(ModelStream::pages).sum();
        let used = pool.used_pages();
        assert_eq!(usize::from(used.0), taken);
        assert_eq!(used.1, used.0);
        assert!(taken <= STREAM_TOTAL / PAGE);
    }
    for process in live {
        let _ = streams.close_all(&mut pool, process).unwrap();
    }
    assert_eq!(pool.used_pages(), (0, 0, 0));
    whole_pool_works(&mut pool, STREAM_PAGES, generations.issue(Slot::Repl));
}

struct ModelBuffer {
    /// Never used twice, unlike a place in the list.
    serial: usize,
    creator: ProcessId,
    size: usize,
    written: usize,
    sealed: bool,
}

struct ModelHold {
    buffer: usize,
    holder: ProcessId,
    from: ProcessId,
    /// The id of an accepted handle.
    id: Option<BufferId>,
    /// The handle of a grant, waiting or accepted.
    handle: Option<[u8; codec::HANDLE]>,
}

impl ModelHold {
    fn waits(&self) -> bool {
        self.id.is_none()
    }

    fn counts_for(&self, process: ProcessId) -> bool {
        if self.waits() {
            self.from == process
        } else {
            self.holder == process
        }
    }
}

#[derive(Default)]
struct BufferModel {
    buffers: Vec<ModelBuffer>,
    holds: Vec<ModelHold>,
}

impl BufferModel {
    /// Drops the buffers that no handle keeps and returns how many.
    fn sweep(&mut self) -> u32 {
        let before = self.buffers.len();
        let holds = &self.holds;
        self.buffers
            .retain(|buffer| holds.iter().any(|hold| hold.buffer == buffer.serial));
        (before - self.buffers.len()) as u32
    }

    fn count(&self, process: ProcessId) -> usize {
        let holds = self.holds.iter();
        holds.filter(|hold| hold.counts_for(process)).count()
    }

    fn pages(&self, which: impl Fn(&ModelBuffer) -> bool) -> usize {
        let buffers = self.buffers.iter().filter(|buffer| which(buffer));
        buffers.map(|buffer| buffer.size.div_ceil(PAGE)).sum()
    }

    /// The hold of an open id and its buffer.
    fn open(&self, id: BufferId) -> Option<(usize, usize)> {
        let hold = self.holds.iter().position(|hold| hold.id == Some(id))?;
        let serial = self.holds[hold].buffer;
        let buffer = self.buffers.iter().position(|b| b.serial == serial)?;
        Some((hold, buffer))
    }
}

#[derive(Default)]
struct BuffersReached {
    full: u32,
    limit: u32,
    freed: u32,
    outlived_creator: u32,
    withdrawn: u32,
}

/// Pages of the pool in the buffer test, so that it fills.
const BUFFER_PAGES: usize = 96;

#[test]
fn random_buffers_agree_with_the_model() {
    let mut memory = std::vec![0; BUFFER_PAGES * PAGE];
    let mut reached = BuffersReached::default();
    for seed in 1..=64 {
        run_buffers(seed * 0x9e37_79b9_7f4a_7c15, &mut memory, &mut reached);
    }
    assert!(reached.full > 0 && reached.limit > 0 && reached.freed > 0);
    assert!(reached.outlived_creator > 0 && reached.withdrawn > 0);
}

fn run_buffers(seed: u64, memory: &mut [u8], reached: &mut BuffersReached) {
    let mut random = Random(seed);
    let mut generations = Generations::new();
    let mut pool = Pool::new(memory);
    let mut buffers = Buffers::new();
    let mut live: Vec<ProcessId> = Vec::new();
    let mut model = BufferModel::default();
    let mut processes = Vec::new();
    let mut handles = Vec::new();
    let mut ids = Vec::new();
    let mut serial = 0;

    for _ in 0..6000 {
        let slot = random.pick(&Slot::ALL).unwrap();
        let current = live.iter().copied().find(|p| p.slot() == slot);
        let process = match current {
            Some(process) if random.below(8) != 0 => process,
            _ => match random.pick(&processes) {
                Some(process) => process,
                None => {
                    let process = generations.issue(slot);
                    processes.push(process);
                    process
                }
            },
        };
        let alive = live.contains(&process);
        match random.below(14) {
            0 => {
                if current.is_none() {
                    let process = generations.issue(slot);
                    processes.push(process);
                    assert_eq!(buffers.start(process), Ok(()));
                    live.push(process);
                }
            }
            1 => {
                if random.below(32) != 0 {
                    continue;
                }
                let got = buffers.close_all(&mut pool, process);
                if !alive {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                assert_eq!(got, Ok(()));
                live.retain(|p| *p != process);
                model
                    .holds
                    .retain(|h| h.holder != process && !(h.waits() && h.from == process));
                reached.freed += model.sweep();
                let dead = model.buffers.iter().any(|b| b.creator == process);
                reached.outlived_creator += u32::from(dead);
            }
            2 => {
                let sizes = [0, 1, 1000, PAGE, 3000, 20 * PAGE, 40 * PAGE];
                let size = random.pick(&sizes).unwrap();
                let got = buffers.create(&mut pool, process, size);
                let taken = model.pages(|_| true);
                let refused = if !alive {
                    Some(Error::Stale)
                } else if model.count(process) == BUFFER_HANDLES {
                    Some(Error::Limit)
                } else if size == 0 {
                    Some(Error::Invalid)
                } else if taken + size.div_ceil(PAGE) > BUFFER_PAGES {
                    Some(Error::Busy)
                } else {
                    None
                };
                if let Some(error) = refused {
                    assert_eq!(got, Err(error));
                    reached.full += u32::from(error == Error::Busy);
                    reached.limit += u32::from(error == Error::Limit);
                    continue;
                }
                let id = got.unwrap();
                assert!(!ids.contains(&id));
                ids.push(id);
                serial += 1;
                model.buffers.push(ModelBuffer {
                    serial,
                    creator: process,
                    size,
                    written: 0,
                    sealed: false,
                });
                model.holds.push(ModelHold {
                    buffer: serial,
                    holder: process,
                    from: process,
                    id: Some(id),
                    handle: None,
                });
            }
            3 | 4 => {
                let Some(id) = mostly(&mut random, &ids, |id| {
                    model
                        .open(id)
                        .is_some_and(|(_, at)| !model.buffers[at].sealed)
                }) else {
                    continue;
                };
                let found = model.open(id);
                let (seed, start) = found.map_or((0, 0), |(_, at)| {
                    (37 * model.buffers[at].serial, model.buffers[at].written)
                });
                let length = random.below(1500) as usize;
                let bytes: Vec<u8> = (start..start + length)
                    .map(|at| pattern(seed, at))
                    .collect();
                let got = buffers.write(&mut pool, id, &bytes);
                let Some((_, at)) = found else {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                };
                let buffer = &mut model.buffers[at];
                let room = buffer.size - buffer.written;
                if buffer.sealed || (room == 0 && length > 0) {
                    assert_eq!(got, Err(Error::Invalid));
                } else {
                    let count = length.min(room).min(BUFFER_COPY);
                    assert_eq!(got, Ok(count));
                    buffer.written += count;
                }
            }
            5 => {
                if random.below(4) != 0 {
                    continue;
                }
                let Some(id) = mostly(&mut random, &ids, |id| model.open(id).is_some()) else {
                    continue;
                };
                let got = buffers.seal(id);
                match model.open(id) {
                    None => assert_eq!(got, Err(Error::Stale)),
                    Some((_, at)) if model.buffers[at].sealed => {
                        assert_eq!(got, Err(Error::Invalid));
                    }
                    Some((_, at)) => {
                        assert_eq!(got, Ok(()));
                        model.buffers[at].sealed = true;
                    }
                }
            }
            6 | 7 => {
                let Some(id) = mostly(&mut random, &ids, |id| model.open(id).is_some()) else {
                    continue;
                };
                // Past the end too.
                let offset = random.below(42 * PAGE as u64) as usize;
                let offset = if random.below(2) == 0 {
                    offset % 3000
                } else {
                    offset
                };
                let mut into = [0; 600];
                let got = buffers.read(&pool, id, offset, &mut into);
                let Some((_, at)) = model.open(id) else {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                };
                let buffer = &model.buffers[at];
                if !buffer.sealed {
                    assert_eq!(got, Err(Error::Invalid));
                    continue;
                }
                let count = buffer.written.saturating_sub(offset).min(BUFFER_COPY);
                assert_eq!(got, Ok(count));
                let seed = 37 * buffer.serial;
                let expected = (offset..offset + count).map(|at| pattern(seed, at));
                assert!(expected.eq(into[..count].iter().copied()));
            }
            8 | 9 => {
                let Some(id) = mostly(&mut random, &ids, |id| {
                    model
                        .open(id)
                        .is_some_and(|(_, at)| model.buffers[at].sealed)
                }) else {
                    continue;
                };
                let peer = mostly(&mut random, &processes, |p| live.contains(&p)).unwrap();
                let got = buffers.grant(id, peer);
                let Some((_, at)) = model.open(id) else {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                };
                let holder = id.process();
                let refused = if !model.buffers[at].sealed || peer == holder {
                    Some(Error::Invalid)
                } else if !live.contains(&peer) {
                    Some(Error::PeerGone)
                } else if model.count(holder) == BUFFER_HANDLES {
                    Some(Error::Limit)
                } else {
                    None
                };
                if let Some(error) = refused {
                    assert_eq!(got, Err(error));
                    reached.limit += u32::from(error == Error::Limit);
                    continue;
                }
                let handle = got.unwrap();
                assert!(!handles.contains(&handle));
                handles.push(handle);
                let buffer = model.buffers[at].serial;
                model.holds.push(ModelHold {
                    buffer,
                    holder: peer,
                    from: holder,
                    id: None,
                    handle: Some(handle),
                });
            }
            10 | 11 => {
                let waits = |handle| {
                    model
                        .holds
                        .iter()
                        .any(|h| h.waits() && h.handle == Some(handle))
                };
                let Some(handle) = mostly(&mut random, &handles, waits) else {
                    continue;
                };
                let found = model.holds.iter().position(|h| h.handle == Some(handle));
                // Mostly the one that the grant names.
                let named = found.map(|at| model.holds[at].holder);
                let caller = named.filter(|_| random.below(4) != 0).unwrap_or(process);
                let got = buffers.accept(caller, &handle);
                if !live.contains(&caller) {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                }
                let offered = found.filter(|at| {
                    let hold = &model.holds[*at];
                    hold.waits() && hold.holder == caller
                });
                let Some(at) = offered else {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                };
                if model.count(caller) == BUFFER_HANDLES {
                    assert_eq!(got, Err(Error::Limit));
                    continue;
                }
                let id = got.unwrap();
                assert!(!ids.contains(&id));
                ids.push(id);
                model.holds[at].id = Some(id);
            }
            12 => {
                let Some(handle) = random.pick(&handles) else {
                    continue;
                };
                let found = model.holds.iter().position(|h| h.handle == Some(handle));
                // Mostly the one that granted it.
                let granter = found.map(|at| model.holds[at].from);
                let caller = granter.filter(|_| random.below(4) != 0).unwrap_or(process);
                if random.below(4) != 0 {
                    continue;
                }
                let got = buffers.withdraw(&mut pool, caller, &handle);
                let own = found.filter(|at| model.holds[*at].from == caller);
                match own {
                    Some(at) if live.contains(&caller) && model.holds[at].waits() => {
                        assert_eq!(got, Ok(()));
                        model.holds.remove(at);
                        reached.freed += model.sweep();
                        reached.withdrawn += 1;
                    }
                    Some(_) if live.contains(&caller) => assert_eq!(got, Err(Error::Busy)),
                    _ => assert_eq!(got, Err(Error::Stale)),
                }
            }
            _ => {
                if random.below(2) != 0 {
                    continue;
                }
                let Some(id) = mostly(&mut random, &ids, |id| model.open(id).is_some()) else {
                    continue;
                };
                let got = buffers.close(&mut pool, id);
                let Some((hold, _)) = model.open(id) else {
                    assert_eq!(got, Err(Error::Stale));
                    continue;
                };
                assert_eq!(got, Ok(()));
                model.holds.remove(hold);
                reached.freed += model.sweep();
            }
        }
        let used = pool.used_pages();
        assert_eq!(usize::from(used.0), model.pages(|_| true));
        assert_eq!(used.2, used.0);
        for process in &live {
            assert!(model.count(*process) <= BUFFER_HANDLES);
            assert!(model.pages(|b| b.creator == *process) <= BUFFER_PER_PROCESS / PAGE);
        }
    }
    for process in live {
        assert_eq!(buffers.close_all(&mut pool, process), Ok(()));
    }
    assert_eq!(pool.used_pages(), (0, 0, 0));
    whole_pool_works(&mut pool, BUFFER_PAGES, generations.issue(Slot::Repl));
}
