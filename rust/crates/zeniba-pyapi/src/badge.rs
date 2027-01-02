//! The module `zeniba`: the events of an app, its name, notices and what runs
//! at its end.

use zeniba_py::Value;

use crate::py_module;

#[py_module(name = "zeniba")]
pub mod zeniba {
    //! What an app hears of the badge.

    use zeniba_core::input::AppButton;
    use zeniba_core::{BUTTON_PRESS, BUTTON_RELEASE};
    use zeniba_py::bind::{Callable, Head, Py, Waits};
    use zeniba_py::handle::{Handle, NewHandle, PyClass};
    use zeniba_py::{Error, Fault, object};

    use super::Value;
    use crate::process::{
        EVERY_MAX, NOTICE_TEXT, ProcessState, READY as READY_KIND, Short, TICK as TICK_KIND,
        WATCHED, Wait, Watched, new_events,
    };
    #[py_class(module = "ipc")]
    use crate::talk::ipc::Service;
    #[py_class(module = "ipc")]
    use crate::talk::ipc::Stream;
    #[py_class(module = "ipc")]
    use crate::talk::ipc::Subscription;

    /// A button went down.
    #[py_const]
    pub const PRESS: i32 = BUTTON_PRESS as i32;
    /// A button went up.
    #[py_const]
    pub const RELEASE: i32 = BUTTON_RELEASE as i32;
    /// The time of `every` has passed.
    #[py_const]
    pub const TICK: i32 = TICK_KIND as i32;
    /// A watched object has something.
    #[py_const]
    pub const READY: i32 = READY_KIND as i32;

    #[py_const]
    pub const A: i32 = AppButton::A as i32;
    #[py_const]
    pub const B: i32 = AppButton::B as i32;
    #[py_const]
    pub const C: i32 = AppButton::C as i32;
    #[py_const]
    pub const UP: i32 = AppButton::Up as i32;
    #[py_const]
    pub const DOWN: i32 = AppButton::Down as i32;

    /// What `events` gives: an endless iterator of `(kind, what)`.
    #[py_class(kind = 16, name = "Events")]
    pub struct Events;

    /// The events of the app, one loop for everything: `(PRESS, button)`,
    /// `(RELEASE, button)` and, every `every` ms, `(TICK, None)`, the first at
    /// once. `ValueError` for an `every` of 0 or above 8,388,607,
    /// `OverflowError` below 0 or from 2**32 on.
    ///
    /// `watch` is a list or tuple of up to 8 services, subscriptions and
    /// reading streams: `(READY, object)` while it has something to receive,
    /// and once when it is closed or, for a stream, over. They are those of
    /// this call: to change the list later does nothing.
    #[py_fn(keywords)]
    pub fn events(
        mut py: Py,
        #[py(default = None)] every: Option<u32>,
        #[py(default = Value::NONE)] watch: Value,
    ) -> Result<NewHandle<Events>, Fault> {
        if every.is_some_and(|every| every == 0 || every > EVERY_MAX) {
            return Err(py.raise(Error::EveryRange));
        }
        let every = every.unwrap_or(0);
        if watch != Value::NONE {
            let length = py.sequence(watch)?;
            if length > WATCHED {
                return Err(py.raise(Error::Raised(object::VALUE_ERROR)));
            }
            for at in 0..length {
                let item = py.item(watch, at)?;
                let parts = py.handle_parts(item)?;
                let kind = parts.map(|parts| parts.0);
                let watchable = [
                    <Service as PyClass>::KIND,
                    <Subscription as PyClass>::KIND,
                    <Stream as PyClass>::KIND,
                ];
                if !kind.is_some_and(|kind| watchable.contains(&kind)) {
                    return Err(py.raise(Error::Raised(object::TYPE_ERROR)));
                }
                if let Some((kind, Some(number))) = parts
                    && kind == <Stream as PyClass>::KIND
                {
                    let end = py.ask_as::<ProcessState>()?.peers.pipes.end(number);
                    if end.and_then(|end| end.writer) == Some(true) {
                        return Err(py.raise(Error::Raised(object::VALUE_ERROR)));
                    }
                }
            }
        }
        let handle = py.new_handle::<Events>()?;
        if watch != Value::NONE {
            let watched = py.tuple_of::<WATCHED>(watch)?;
            py.attach(&handle, watched)?;
        }
        py.commit_open(handle, (), |_: &mut ProcessState, ()| Ok(new_events(every)))
    }

    #[py_method(Events, name = "__next__", finish = next_done,
                returns = "tuple[int, int | Service | Subscription | Stream | None]")]
    pub fn next(mut py: Py, this: Handle<Events>) -> Result<Waits<(Handle<Events>,)>, Fault> {
        let mut watched = [Watched::Nothing; WATCHED];
        if let Some(list) = py.attached(&this)? {
            let length = py.sequence(list)?.min(WATCHED);
            for (at, place) in watched.iter_mut().enumerate().take(length) {
                let item = py.item(list, at)?;
                if let Some((_, number)) = py.handle_parts(item)? {
                    *place = Watched::Object(number);
                }
            }
        }
        let state = py.commit::<ProcessState>()?;
        let operation = state.new_operation();
        state.wait(Wait::Next {
            operation,
            timer: None,
            watched,
        });
        Ok(Waits::new(operation, (this,)))
    }

    /// The runner gives the kind and the button in one small number.
    #[py_finish]
    pub fn next_done(mut py: Py, outcome: Value, this: Handle<Events>) -> Result<Value, Fault> {
        let code = outcome.as_int().ok_or(Fault::Corrupt)?;
        let (kind, button) = (code >> 8, code & 0xFF);
        let event = if kind == READY {
            let list = py.attached(&this)?.ok_or(Fault::Corrupt)?;
            let object = py.item(list, usize::try_from(button).unwrap_or_default())?;
            py.value((kind, object))?
        } else {
            let what = (kind != TICK).then_some(button);
            py.value((kind, what))?
        };
        let kind = u16::try_from(kind).map_err(|_| Fault::Corrupt)?;
        if let Some(number) = py.ask_as::<ProcessState>()?.next_number() {
            py.renumber(&this, number)?;
        }
        py.commit::<ProcessState>()?.taken(kind);
        Ok(event)
    }

    /// The name of the folder of the app.
    #[py_fn(returns = "str")]
    pub fn name(mut py: Py) -> Result<Value, Fault> {
        let name = py.ask_as::<ProcessState>()?.name;
        py.new_str(name.as_str())
    }

    /// Asks the wearer to look, from a background program. `title` and `text`
    /// are cut to 50 bytes. `OSError(EPERM)` in the foreground,
    /// `OSError(EBUSY)` within 9.9 s of the last notice or while one waits:
    /// the program tries again later. A loop of 10 s is not refused for a tick
    /// that comes a little early.
    #[py_fn(finish = notified)]
    pub fn notify(mut py: Py, title: Head, text: Head) -> Result<Waits<()>, Fault> {
        if py.ask_as::<ProcessState>()?.foreground {
            return Err(py.raise(Error::NotPermitted));
        }
        // More than is kept, so that `Short` cuts at a character.
        let mut heads = [[0; NOTICE_TEXT + 4]; 2];
        let [first, second] = &mut heads;
        let title = Short::<NOTICE_TEXT>::new(py.start_of(title, first)?);
        let text = Short::<NOTICE_TEXT>::new(py.start_of(text, second)?);
        let state = py.commit::<ProcessState>()?;
        let operation = state.new_operation();
        state.wait(Wait::Notify {
            operation,
            title,
            text,
        });
        Ok(Waits::new(operation, ()))
    }

    #[py_finish]
    pub fn notified(mut py: Py, outcome: Value) -> Result<(), Fault> {
        match outcome == Value::TRUE {
            true => Ok(()),
            false => Err(py.raise(Error::Busy)),
        }
    }

    /// Runs `function` when the app is stopped or ends, in place of the one
    /// given before. `None` takes it away.
    #[py_fn]
    pub fn on_exit(mut py: Py, function: Option<Callable>) -> Result<(), Fault> {
        let Some(function) = function else {
            let Some(old) = py.ask_as::<ProcessState>()?.on_exit else {
                return Ok(());
            };
            py.commit_release::<ProcessState>(old)?.on_exit = None;
            return Ok(());
        };
        py.commit_callback(function, (), |state: &mut ProcessState, number, ()| {
            Ok(state.on_exit.replace(number))
        })
    }
}
