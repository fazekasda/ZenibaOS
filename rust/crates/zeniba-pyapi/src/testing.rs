//! What the tests share with the processes that they run.

extern crate std;

use core::sync::atomic::{AtomicU64, Ordering};

use std::boxed::Box;
use std::sync::{Arc, Mutex, MutexGuard};
use std::vec;

use zeniba_core::{Ipc, MESSAGE, PAGE, RequestValues, TOPIC_VALUE, TOPICS, Time, TopicValues};

use crate::runner::{Platform, Runner, Turn};

/// [`Ipc`] with its lock and its time, as the owner of the processes holds it.
#[derive(Clone)]
pub struct Shared {
    ipc: Arc<Mutex<Ipc<'static>>>,
    now: Arc<AtomicU64>,
}

impl Default for Shared {
    fn default() -> Self {
        let requests: &mut RequestValues = Box::leak(Box::new([[0; MESSAGE]; 16]));
        let topics: &mut TopicValues = Box::leak(Box::new([[0; TOPIC_VALUE]; TOPICS]));
        let pool = Box::leak(vec![0; 256 * PAGE].into_boxed_slice());
        Self {
            ipc: Arc::new(Mutex::new(Ipc::new(requests, topics, pool))),
            now: Arc::default(),
        }
    }
}

impl Shared {
    /// Fails if the lock is held: by a process that runs, or twice.
    pub fn lock(&self) -> MutexGuard<'_, Ipc<'static>> {
        self.ipc.try_lock().expect("the lock is held")
    }

    pub fn set(&self, now: Time) {
        self.now.store(now.0, Ordering::Relaxed);
    }

    pub fn with<R>(&self, with: impl FnOnce(&mut Ipc<'_>, Time) -> R) -> R {
        let now = Time(self.now.load(Ordering::Relaxed));
        with(&mut self.lock(), now)
    }

    /// One slice at `now`.
    pub fn slice<P: Platform>(&self, runner: &mut Runner<'_, P>, now: Time, fuel: u32) -> Turn {
        self.set(now);
        runner.slice(fuel)
    }
}
