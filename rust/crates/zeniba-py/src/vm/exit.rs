//! The `SystemExit` that ended a program, for a host that has to leave with its
//! value as `ports/unix/main.c` does.

use super::{Frame, State, Status, Vm};
use crate::exception;
use crate::{Fault, Value, int, object};

/// The value of an uncaught `SystemExit`: its first argument.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SystemExit {
    /// No argument, or `None`.
    None,
    /// An `int`, cut to its lowest 8 bits.
    Int(u8),
    Bool(bool),
    /// Any other value. [`Vm::print_system_exit`] writes it.
    Other,
}

impl Vm<'_> {
    /// `None` unless an uncaught `SystemExit` has ended the program.
    pub fn system_exit(&mut self) -> Result<Option<SystemExit>, Fault> {
        let Some(raised) = self.exception() else {
            return Ok(None);
        };
        let class = exception::base_class_of(&self.heap, raised)?;
        if !exception::is_subclass(class, object::SYSTEM_EXIT) {
            return Ok(None);
        }
        let args = exception::args(&mut self.context(), raised)?;
        let value = match args {
            Value::EMPTY_TUPLE => Value::NONE,
            _ => self.heap.values(args)?.get(0).ok_or(Fault::Corrupt)?,
        };
        Ok(Some(match value {
            Value::NONE => SystemExit::None,
            Value::FALSE => SystemExit::Bool(false),
            Value::TRUE => SystemExit::Bool(true),
            _ if int::is_int(&self.heap, value)? => {
                let mask = Value::int(u8::MAX.into()).ok_or(Fault::Corrupt)?;
                let low = int::and(&mut self.heap, value, mask)?;
                let low = low.as_int().ok_or(Fault::Corrupt)?;
                SystemExit::Int(u8::try_from(low).map_err(|_| Fault::Corrupt)?)
            }
            _ => SystemExit::Other,
        }))
    }

    /// The first frame of a VM whose program has ended, which writes `value`.
    fn start_message(&mut self, value: Value) -> Result<(), Fault> {
        let slots = self.stack.get_mut(..2).ok_or(Fault::Corrupt)?;
        slots.copy_from_slice(&[value, Value::NULL]);
        self.push_frame(Frame {
            function: object::EXIT_MESSAGE,
            size: 2,
            n_state: 2,
            sp: 1,
            ..Frame::EMPTY
        })?;
        self.raised = Value::NULL;
        self.state = State::Running;
        Ok(())
    }

    /// Writes `str` of the first argument of that `SystemExit` and a new line, as
    /// `pyexec.c` prints `mp_obj_exception_get_value`. It runs to the end, so it
    /// is for a host without a limit on time. It runs in a frame, for the
    /// argument may be a container or have a `__str__` of the program. After
    /// it the VM has ended, and [`Self::system_exit`] says nothing any more.
    pub fn print_system_exit(&mut self) -> Result<(), Fault> {
        let Some(raised) = self.exception() else {
            return Ok(());
        };
        let mut context = self.context();
        let args = exception::args(&mut context, raised)?;
        if args == Value::EMPTY_TUPLE {
            return Ok(());
        }
        let value = context.heap.values(args)?.get(0).ok_or(Fault::Corrupt)?;
        self.start_message(value)?;
        loop {
            match self.run(u32::MAX) {
                Status::Spent => {}
                Status::Corrupt => return Err(Fault::Corrupt),
                // What `__str__` raises, or a wait in it, ends the message.
                Status::Finished | Status::Failed | Status::Waiting(_) => return Ok(()),
            }
        }
    }

}
