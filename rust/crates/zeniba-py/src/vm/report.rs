//! What a host does with exceptions: it raises one in the program from
//! outside, and it prints the one that ended the program.
//!
//! The text is that of `mp_obj_print_exception` (`py/obj.c`, MIT).

// The text of the report follows `mp_obj_print_exception`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/obj.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George
// Where an outside exception is taken and which instructions add a traceback
// entry follow `vm.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/vm.c, MIT.
// Copyright (c) 2013-2019 Damien P. George
// Copyright (c) 2014-2015 Paul Sokolovsky

use super::{State, Vm};
use crate::class;
use crate::exception::text::{self, Cursor, ERRNO_PARTS, Part, Shown, Spent};
use crate::exception::{self, trace};
use crate::heap::Heap;
use crate::object::{self, Object, static_object};
use crate::{Error, Fault, ReportPart, Value, opcode};

/// The pieces of the line of one traceback entry.
const PIECES: usize = 7;

/// How far the report of the uncaught exception has been written.
#[derive(Clone, Copy)]
pub(super) struct Report {
    /// The message, which is found once.
    shown: Shown,
    part: usize,
    cursor: Cursor,
    /// The parts of the message that stood before an exception behind an error
    /// number, whose own message `shown` then is.
    before: usize,
    /// All of it has been written.
    pub(super) written: bool,
    /// The links of the chain of exceptions that have been followed.
    links: usize,
}

impl Vm<'_> {
    /// Raises an exception of this class in the program, such as
    /// `KeyboardInterrupt`, at its next branch. A later call replaces one that
    /// has not been raised yet. One made between two programs is raised in the
    /// next one. The program can catch it. A built-in function
    /// that goes through an iterator takes it at every 1,024th item.
    pub fn raise(&mut self, class: Value) -> Result<(), Fault> {
        if !exception::is_exception_type(class) {
            return Err(Fault::Corrupt);
        }
        self.interrupted = class;
        Ok(())
    }

    /// Whether the next step is a jump that may take an outside exception, one
    /// after which MicroPython looks for a pending exception. `POP_EXCEPT_JUMP`
    /// is left out: before it, the handler of a completed `try` body still
    /// counts, and MicroPython looks after it has popped that handler.
    /// Anywhere else the exception could come between an `__enter__` and its
    /// handler, or between a body and its cleanup.
    pub(super) fn at_branch(&self) -> Result<bool, Fault> {
        let frame = self.frame()?;
        // A native frame takes it at some of the items that it asks for.
        if frame.phase != 0 || frame.code.is_null() {
            return Ok(false);
        }
        let code = crate::code::read(&self.heap, frame.code)?;
        let op = code.bytecode(&self.heap)?.get(frame.ip as usize);
        Ok(matches!(
            op,
            Some(
                &(opcode::JUMP
                    | opcode::POP_JUMP_IF_TRUE
                    | opcode::POP_JUMP_IF_FALSE
                    | opcode::JUMP_IF_TRUE_OR_POP
                    | opcode::JUMP_IF_FALSE_OR_POP
                    | opcode::UNWIND_JUMP)
            )
        ))
    }

    /// Raises what [`Vm::raise`] has asked for, between two steps.
    pub(super) fn take_interrupt(&mut self) -> Result<(), Fault> {
        // A branch allocates nothing, so no repeat after a collection is lost.
        self.collected = false;
        let class = core::mem::replace(&mut self.interrupted, Value::NULL);
        if class == object::KEYBOARD_INTERRUPT {
            // It needs no memory, and keeps no frames from the last time.
            trace::clear(&mut self.heap, self.keyboard_interrupt)?;
            self.raised = self.keyboard_interrupt;
        } else if exception::is_instance(&self.heap, class)? {
            // What left an interrupting call.
            self.raised = class;
        } else {
            self.error = Some(Error::Raised(class));
        }
        Ok(())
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
            None => {
                let (shown, links) = self.scan(raised)?;
                Report {
                    shown,
                    part: 0,
                    cursor: Cursor::default(),
                    before: 0,
                    links,
                    written: false,
                }
            }
        };
        let done = loop {
            if let Shown::Further(next) = report.shown {
                if self.fuel == 0 {
                    break false;
                }
                let (shown, links) = self.scan(next)?;
                report.links += links;
                // A ring is left out, and the line ends where it stands.
                report.shown = match report.links > text::MAX_CHAIN {
                    true => Shown::Nothing,
                    false => shown,
                };
                continue;
            }
            if let Some(second) = self.behind_errno(raised, &report)? {
                report.shown = Shown::Further(second);
                report.before += ERRNO_PARTS;
                report.links += 1;
                continue;
            }
            let Some((part, field)) = self.report_part(raised, &report)? else {
                break true;
            };
            if self.fuel == 0 {
                break false;
            }
            self.context().host.report_part(field);
            if text::write_part(&mut self.context(), part, &mut report.cursor)? {
                report.part += 1;
                report.cursor = Cursor::default();
            }
        };
        report.written = done;
        self.report = Some(report);
        Ok(done)
    }

    /// What an exception shows, and the links that it took to find out.
    fn scan(&mut self, exception: Value) -> Result<(Shown, usize), Fault> {
        let mut spent = Spent::default();
        let shown = text::shown_within(&mut self.context(), exception, false, &mut spent)?.0;
        Ok((shown, spent.links))
    }

    /// The exception that is the second argument of an `OSError` with an error
    /// number, when the report has got there.
    fn behind_errno(&self, raised: Value, report: &Report) -> Result<Option<Value>, Fault> {
        // The traceback with its first line, then the class and `: `.
        let traceback = traceback_len(&self.heap, raised)?;
        match report.part.checked_sub(traceback + 2 + report.before) {
            Some(n) => text::behind_errno(&self.heap, report.shown, n),
            None => Ok(None),
        }
    }

    /// The piece of the report that is next.
    fn report_part(
        &mut self,
        raised: Value,
        report: &Report,
    ) -> Result<Option<(Part, ReportPart)>, Fault> {
        let (shown, before) = (report.shown, report.before);
        let lines = traceback_len(&self.heap, raised)?;
        let Some(n) = report.part.checked_sub(lines) else {
            let part = traceback_part(&self.heap, raised, report.part)?;
            let field = match report.part.checked_sub(1).map(|at| at % PIECES) {
                Some(0) => ReportPart::Frame,
                Some(1) => ReportPart::File,
                Some(3) => ReportPart::Line,
                _ => ReportPart::Other,
            };
            return Ok(Some((part, field)));
        };
        Ok(match n {
            0 => Some((class_name(&self.heap, raised)?, ReportPart::Class)),
            1 => Some((Part::Lit(b": "), ReportPart::Other)),
            _ => {
                let context = self.context();
                let at = (n - 2).checked_sub(before).ok_or(Fault::Corrupt)?;
                match text::part(&context, shown, at)? {
                    Some(part) => Some((part, ReportPart::Message)),
                    // One line end behind the last part of the message.
                    None if at == 0 || text::part(&context, shown, at - 1)?.is_some() => {
                        Some((Part::Lit(b"\n"), ReportPart::Other))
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
        // An exception of the start keeps the room that it has.
        if raised != self.memory_error
            && raised != self.keyboard_interrupt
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
        self.context().charge(8 + code.line_bytes() / 4);
        let entry = trace::Entry {
            file: code.file(&self.heap)?,
            line: code.source_line(&self.heap, offset)?,
            function: code.name(&self.heap)?,
        };
        trace::add(&mut self.heap, raised, entry)
    }
}

/// The parts of the traceback of an exception, none without entries.
pub(super) fn traceback_len(heap: &Heap<'_>, raised: Value) -> Result<usize, Fault> {
    Ok(match trace::len(heap, raised)? {
        0 => 0,
        entries => 1 + entries * PIECES,
    })
}

/// Part `n` of the traceback, which is below [`traceback_len`].
pub(super) fn traceback_part(heap: &Heap<'_>, raised: Value, n: usize) -> Result<Part, Fault> {
    let Some(at) = n.checked_sub(1) else {
        return Ok(Part::Lit(b"Traceback (most recent call last):\n"));
    };
    // The outermost frame comes first.
    let behind = 1 + at / PIECES;
    let entry = trace::len(heap, raised)?
        .checked_sub(behind)
        .ok_or(Fault::Corrupt)?;
    let entry = trace::entry(heap, raised, entry)?;
    Ok(match at % PIECES {
        0 => Part::Lit(b"  File \""),
        1 => Part::Text(entry.file),
        2 => Part::Lit(b"\", line "),
        3 => Part::Num(entry.line),
        // A source that could not be parsed has no function.
        4 if entry.function.is_null() => Part::Lit(b""),
        5 if entry.function.is_null() => Part::Lit(b""),
        4 => Part::Lit(b", in "),
        5 => Part::Text(entry.function),
        _ => Part::Lit(b"\n"),
    })
}

/// The name of the class of an exception.
pub(super) fn class_name(heap: &Heap<'_>, raised: Value) -> Result<Part, Fault> {
    let class = exception::class_of(heap, raised)?;
    Ok(Part::Text(match static_object(class) {
        Some(Object::Type(kind)) => kind.name,
        _ if class::is_class(heap, class)? => class::name(heap, class)?,
        _ => return Err(Fault::Corrupt),
    }))
}
