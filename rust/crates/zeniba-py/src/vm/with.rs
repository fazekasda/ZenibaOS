//! `with`, which calls Python twice (`py/vm.c`, MIT, gives the behaviour).
//!
//! Each of the two instructions runs several times. `Frame::phase` says how
//! far it is, and a call from them puts its value on the operand stack and
//! leaves the instruction offset where it is.

// The operand layouts and the cases of the two instructions follow `vm.c`.
// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/vm.c, MIT.
// Copyright (c) 2013-2019 Damien P. George
// Copyright (c) 2014-2015 Paul Sokolovsky

use super::Vm;
use super::call::{After, Site};
use super::special;
use super::step::Flow;
use crate::attribute::{Invoke, Loaded};
use crate::{Fault, Value, exception, names, object, ops};

// The phases of `SETUP_WITH`, after 0 which loads `__exit__`.
const EXIT_GIVEN: u8 = 1;
const LOAD_ENTER: u8 = 2;
const ENTER_GIVEN: u8 = 3;
const CALL_ENTER: u8 = 4;
const ENTERED: u8 = 5;

// The phases of `WITH_CLEANUP`, by what was on top of `__exit__` and `self`.
const NORMAL: u8 = 1;
const PENDING: u8 = 2;
const RAISED: u8 = 3;
/// Added to them when `__exit__` has returned.
const RETURNED: u8 = 3;

impl Vm<'_> {
    /// `SETUP_WITH`: the context manager becomes `__exit__` and `self`, then
    /// `__enter__` is called and its value pushed behind a new handler. Either
    /// name can take a call to load, of a property or of `__getattr__`. The
    /// manager stays in its slot until both are loaded.
    pub(super) fn setup_with(&mut self, n_exc_stack: u16, target: u32) -> Result<Flow, Fault> {
        match self.frame()?.phase {
            0 => {
                let manager = self.operand(0)?;
                match ops::load(&mut self.context(), manager, names::__EXIT__)? {
                    Loaded::Found(exit, exit_self) => {
                        self.check_room(2)?;
                        self.push(exit)?;
                        self.push(exit_self)?;
                        self.frame_mut()?.phase = LOAD_ENTER;
                        Ok(Flow::Stay)
                    }
                    Loaded::Call(invoke) => self.load_by_call(&invoke, EXIT_GIVEN),
                }
            }
            EXIT_GIVEN => {
                // What a call gave is no method of anything.
                self.push(Value::NULL)?;
                self.frame_mut()?.phase = LOAD_ENTER;
                Ok(Flow::Stay)
            }
            LOAD_ENTER => {
                let manager = self.operand(2)?;
                match ops::load(&mut self.context(), manager, names::__ENTER__)? {
                    Loaded::Found(enter, enter_self) => self.lay_out_enter(enter, enter_self),
                    Loaded::Call(invoke) => self.load_by_call(&invoke, ENTER_GIVEN),
                }
            }
            ENTER_GIVEN => {
                let enter = self.operand(0)?;
                self.drop_operands(1)?;
                self.lay_out_enter(enter, Value::NULL)
            }
            CALL_ENTER => self.call_from(Site::method(0), After::Resume(ENTERED)),
            ENTERED => {
                let depth = usize::from(self.frame()?.sp)
                    .checked_sub(1)
                    .ok_or(Fault::Corrupt)?;
                self.push_handler(n_exc_stack, target, depth, true)?;
                Ok(Flow::Next)
            }
            _ => Err(Fault::Corrupt),
        }
    }

    /// The call that gives `__enter__` or `__exit__`, whose value is pushed.
    fn load_by_call(&mut self, invoke: &Invoke, phase: u8) -> Result<Flow, Fault> {
        self.push_operation(object::ACCESS, &invoke.slots(), 0, After::Resume(phase))
    }

    /// Turns `manager, exit, self` into `exit, self, enter, self`.
    fn lay_out_enter(&mut self, enter: Value, enter_self: Value) -> Result<Flow, Fault> {
        let (exit, exit_self) = (self.operand(1)?, self.peek_value(0)?);
        self.check_room(1)?;
        self.set_operand(2, exit)?;
        self.set_operand(1, exit_self)?;
        self.set_operand(0, enter)?;
        self.push(enter_self)?;
        self.frame_mut()?.phase = CALL_ENTER;
        Ok(Flow::Stay)
    }

    /// `WITH_CLEANUP`: calls `__exit__` and leaves what `END_FINALLY` needs.
    pub(super) fn with_cleanup(&mut self) -> Result<Flow, Fault> {
        match self.frame()?.phase {
            0 => self.lay_out_exit(),
            phase @ (NORMAL | PENDING | RAISED) => {
                self.call_from(Site::method(3), After::Resume(phase + RETURNED))
            }
            phase => self.after_exit(phase.checked_sub(RETURNED).ok_or(Fault::Corrupt)?),
        }
    }

    /// Lays out `__exit__(self, type, value, None)`.
    fn lay_out_exit(&mut self) -> Result<Flow, Fault> {
        let top = self.peek(0)?;
        let (phase, class, value, below) = if top == Value::NONE {
            (NORMAL, Value::NONE, Value::NONE, 1)
        } else if top == Value::MARKER {
            if self.peek(1)? != Value::MARKER {
                return Err(Fault::Corrupt);
            }
            (PENDING, Value::NONE, Value::NONE, 2)
        } else if exception::is_instance(&self.heap, top)? {
            // The handler keeps it: the call consumes its arguments.
            let at = self.running_finally()?;
            self.set_handler_data(at, top)?;
            (RAISED, exception::class_of(&self.heap, top)?, top, 1)
        } else {
            return Err(Fault::Corrupt);
        };
        self.check_room(3 - below)?;
        self.drop_operands(below)?;
        for argument in [class, value, Value::NONE] {
            self.push(argument)?;
        }
        self.frame_mut()?.phase = phase;
        Ok(Flow::Stay)
    }

    fn after_exit(&mut self, phase: u8) -> Result<Flow, Fault> {
        let result = self.operand(0)?;
        match phase {
            NORMAL => self.set_operand(0, Value::NONE)?,
            PENDING => {
                self.check_room(1)?;
                self.set_operand(0, Value::MARKER)?;
                self.push(Value::MARKER)?;
            }
            RAISED => {
                // A method says whether an instance is true, and its answer
                // takes the place of the instance.
                if let Some(slots) = special::truth(&mut self.context(), result)? {
                    return self.start_special(&slots, 1, After::Resume(phase + RETURNED));
                }
                let silence = ops::truth(&mut self.context(), result)?;
                let at = self.running_finally()?;
                let exception = self.handler_data(at)?;
                if !exception::is_instance(&self.heap, exception)? {
                    return Err(Fault::Corrupt);
                }
                self.set_handler_data(at, Value::NULL)?;
                self.set_operand(0, if silence { Value::NONE } else { exception })?;
            }
            _ => return Err(Fault::Corrupt),
        }
        Ok(Flow::Next)
    }
}
