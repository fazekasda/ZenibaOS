//! What a host does with exceptions: it raises one in the program from
//! outside, and it prints the one that ended the program.
//!
//! The text is that of `mp_obj_print_exception` (`py/obj.c`, MIT).

use super::{State, Vm};
use crate::exception::text::{self, Cursor, Part, Shown};
use crate::exception::{self, trace};
use crate::object::{Object, static_object};
use crate::{Error, Fault, Value};

/// The pieces of the line of one traceback entry.
const PIECES: usize = 7;

/// How far the report of the uncaught exception has been written.
#[derive(Clone, Copy)]
pub(super) struct Report {
    /// The message, which is found once.
    shown: Shown,
    part: usize,
    cursor: Cursor,
}

impl Vm<'_> {
    /// Raises an exception of this class in the program, such as
    /// `KeyboardInterrupt` to stop it, before its next instruction. A later
    /// call replaces one that has not been raised yet.
    pub fn raise(&mut self, class: Value) -> Result<(), Fault> {
        if !exception::is_exception_type(class) {
            return Err(Fault::Corrupt);
        }
        self.interrupted = class;
        Ok(())
    }

    /// Raises what [`Vm::raise`] has asked for, between two steps.
    pub(super) fn take_interrupt(&mut self) {
        // The step that would have run next has changed nothing.
        self.collected = false;
        self.error = Some(Error::Raised(self.interrupted));
        self.interrupted = Value::NULL;
    }

    /// Writes the next pieces of the traceback and message of the exception
    /// that ended the program, until the fuel is used up. `true` when all is
    /// written, and without such an exception. It allocates nothing.
    pub fn print_exception(&mut self, fuel: u32) -> Result<bool, Fault> {
        let Some(raised) = self.exception() else {
            return Ok(true);
        };
        self.fuel = fuel;
        let mut report = match self.report {
            Some(report) => report,
            None => Report {
                shown: text::shown(&mut self.context(), raised)?,
                part: 0,
                cursor: Cursor::default(),
            },
        };
        let done = loop {
            let Some(part) = self.report_part(raised, report.shown, report.part)? else {
                break true;
            };
            if self.fuel == 0 {
                break false;
            }
            if text::write_part(&mut self.context(), part, &mut report.cursor)? {
                report.part += 1;
                report.cursor = Cursor::default();
            }
        };
        self.report = Some(report);
        Ok(done)
    }

    /// Piece `n` of the report.
    fn report_part(
        &mut self,
        raised: Value,
        shown: Shown,
        n: usize,
    ) -> Result<Option<Part>, Fault> {
        let entries = trace::len(&self.heap, raised)?;
        let mut n = n;
        if entries != 0 {
            let Some(at) = n.checked_sub(1) else {
                return Ok(Some(Part::Lit(b"Traceback (most recent call last):\n")));
            };
            if at / PIECES < entries {
                // The outermost frame comes first.
                let entry = trace::entry(&self.heap, raised, entries - 1 - at / PIECES)?;
                return Ok(Some(match at % PIECES {
                    0 => Part::Lit(b"  File \""),
                    1 => Part::Text(entry.file),
                    2 => Part::Lit(b"\", line "),
                    3 => Part::Num(entry.line),
                    4 => Part::Lit(b", in "),
                    5 => Part::Text(entry.function),
                    _ => Part::Lit(b"\n"),
                }));
            }
            n = at - entries * PIECES;
        }
        let class = exception::class_of(&self.heap, raised)?;
        let Some(Object::Type(kind)) = static_object(class) else {
            return Err(Fault::Corrupt);
        };
        Ok(match n {
            0 => Some(Part::Text(kind.name)),
            1 => Some(Part::Lit(b": ")),
            _ => {
                let context = self.context();
                match text::part(&context, shown, n - 2)? {
                    Some(part) => Some(part),
                    // One line end behind the last part of the message.
                    None if n == 2 || text::part(&context, shown, n - 3)?.is_some() => {
                        Some(Part::Lit(b"\n"))
                    }
                    None => None,
                }
            }
        })
    }

    /// Notes the top frame in the traceback of the exception that leaves it.
    /// `END_FINALLY` and a bare `raise` pass an exception on, which has its
    /// entry for this frame already. Without memory the entry is left out.
    pub(super) fn add_traceback(&mut self) -> Result<(), Fault> {
        if self.state != State::Running {
            return Ok(());
        }
        let frame = self.frame()?;
        let (module, offset) = (frame.code, frame.ip);
        let code = crate::code::read(&self.heap, module)?;
        let op = code.bytecode(&self.heap)?.get(offset as usize).copied();
        if matches!(
            op,
            Some(crate::opcode::END_FINALLY | crate::opcode::RAISE_LAST)
        ) {
            return Ok(());
        }
        let raised = self.raised;
        // The `MemoryError` of the start keeps the room that it has.
        if raised != self.memory_error
            && let Some(entries) = trace::grows(&self.heap, raised)?
        {
            match trace::reserve(&mut self.heap, raised, entries) {
                // After a collection has not helped, do without.
                Err(Fault::NoSpace) if self.collected => {}
                result => result?,
            }
        }
        if trace::len(&self.heap, raised)? == trace::MAX_ENTRIES {
            return Ok(());
        }
        // The line table is read through.
        self.context().charge(8);
        let entry = trace::Entry {
            file: code.file(&self.heap)?,
            line: code.source_line(&self.heap, offset)?,
            function: code.name(&self.heap)?,
        };
        trace::add(&mut self.heap, raised, entry)
    }
}
