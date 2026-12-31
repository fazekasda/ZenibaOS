//! The `SystemExit` that ended a program, for a host that has to leave with its
//! value as `ports/unix/main.c` does.

use super::Vm;
use crate::exception::{self, text};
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

    /// Writes `str` of the first argument of that `SystemExit` and a new line, as
    /// `pyexec.c` prints `mp_obj_exception_get_value`. It runs to the end, so it
    /// is for a host without a limit on time.
    pub fn print_system_exit(&mut self) -> Result<(), Fault> {
        let Some(raised) = self.exception() else {
            return Ok(());
        };
        self.fuel = u32::MAX;
        let mut context = self.context();
        let args = exception::args(&mut context, raised)?;
        if args == Value::EMPTY_TUPLE {
            return Ok(());
        }
        let value = context.heap.values(args)?.get(0).ok_or(Fault::Corrupt)?;
        // A list, another container or a class still shows as `...`: RS13 brings
        // their `repr`.
        let mut links = 0;
        let mut shown = if exception::is_instance(context.heap, value)? {
            text::shown_to_end(&mut context, value, &mut links)?.unwrap_or(text::Shown::Nothing)
        } else {
            text::Shown::One(value)
        };
        let mut n = 0;
        loop {
            if let Some(second) = text::behind_errno(context.heap, shown, n)? {
                links += 1;
                // A ring of exceptions is left out.
                let next = match links > text::MAX_CHAIN {
                    true => None,
                    false => text::shown_to_end(&mut context, second, &mut links)?,
                };
                (shown, n) = (next.unwrap_or(text::Shown::Nothing), 0);
                continue;
            }
            let Some(part) = text::part(&context, shown, n)? else {
                break;
            };
            let mut cursor = text::Cursor::default();
            while !text::write_part(&mut context, part, &mut cursor)? {}
            n += 1;
        }
        context.host.write(b"\n");
        Ok(())
    }
}
