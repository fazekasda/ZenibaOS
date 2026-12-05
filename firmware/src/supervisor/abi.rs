// SPDX-License-Identifier: Apache-2.0
//! Fixed-layout messages exchanged with the C runtime adapter.
//!
//! Rust sends a [`RawCommand`] to a slot's dispatcher and receives exactly one
//! [`RawAck`] for it. Both are 16-byte, 4-byte-aligned C structs with no
//! Rust enums inside, so C can neither observe nor create an invalid Rust
//! value. Every acknowledgement is validated before the supervisor sees it.

use super::{Ack, AppRef, Command, Event, InstanceId, Outcome, Slot};

pub const COMMAND_LAUNCH: u8 = 1;
pub const COMMAND_EVENT: u8 = 2;
pub const COMMAND_STOP: u8 = 3;

/// The callback returned normally. Required for stop acknowledgements.
pub const STATUS_CONTINUE: u8 = 0;
/// The guest asked to exit.
pub const STATUS_EXIT: u8 = 1;
/// The callback raised; `detail` carries the bounded error code.
pub const STATUS_RAISED: u8 = 2;

/// A command for the dispatcher of `slot`. `seq` identifies this command and
/// is never 0.
///
/// | `kind` | `event_kind` | `arg` |
/// | --- | --- | --- |
/// | `COMMAND_LAUNCH` | 0 | [`AppRef`] of the entry point |
/// | `COMMAND_EVENT` | [`Event::kind`] | [`Event::arg`] |
/// | `COMMAND_STOP` | 0 | 0 |
#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct RawCommand {
    pub kind: u8,
    pub slot: u8,
    pub event_kind: u16,
    pub generation: u32,
    pub seq: u32,
    pub arg: u32,
}

/// The dispatcher's reply. `kind` repeats the command kind it answers and
/// `slot`/`generation`/`seq` repeat the command's values. `reserved` is zero.
#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct RawAck {
    pub kind: u8,
    pub slot: u8,
    pub status: u8,
    pub reserved: u8,
    pub generation: u32,
    pub seq: u32,
    pub detail: u32,
}

const _: () = {
    assert!(core::mem::size_of::<RawCommand>() == 16);
    assert!(core::mem::align_of::<RawCommand>() == 4);
    assert!(core::mem::size_of::<RawAck>() == 16);
    assert!(core::mem::align_of::<RawAck>() == 4);
};

/// Why a [`RawAck`] was rejected.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AbiError {
    Kind(u8),
    Slot(u8),
    Status(u8),
    /// Generation 0 is never issued.
    Generation,
    /// Sequence number 0 is never issued.
    Seq,
    /// Reserved bytes or unused fields were not zero.
    Reserved,
}

impl From<Command> for RawCommand {
    fn from(command: Command) -> Self {
        let instance = command.instance();
        let (kind, event_kind, arg) = match command {
            Command::Launch { app, .. } => (COMMAND_LAUNCH, 0, app.0),
            Command::Event { event, .. } => (COMMAND_EVENT, event.kind, event.arg),
            Command::Stop { .. } => (COMMAND_STOP, 0, 0),
        };
        Self {
            kind,
            slot: instance.slot as u8,
            event_kind,
            generation: instance.generation,
            seq: command.seq(),
            arg,
        }
    }
}

impl RawCommand {
    /// Decodes a command, as the C adapter would read it. Used by host fakes.
    pub fn decode(self) -> Result<Command, AbiError> {
        let instance = instance(self.slot, self.generation)?;
        let seq = seq(self.seq)?;
        match self.kind {
            COMMAND_LAUNCH if self.event_kind == 0 => Ok(Command::Launch {
                instance,
                seq,
                app: AppRef(self.arg),
            }),
            COMMAND_EVENT => Ok(Command::Event {
                instance,
                seq,
                event: Event {
                    kind: self.event_kind,
                    arg: self.arg,
                },
            }),
            COMMAND_STOP if self.event_kind == 0 && self.arg == 0 => {
                Ok(Command::Stop { instance, seq })
            }
            COMMAND_LAUNCH | COMMAND_STOP => Err(AbiError::Reserved),
            kind => Err(AbiError::Kind(kind)),
        }
    }
}

impl From<Ack> for RawAck {
    fn from(ack: Ack) -> Self {
        let instance = ack.instance();
        let (kind, outcome) = match ack {
            Ack::Launched { outcome, .. } => (COMMAND_LAUNCH, outcome),
            Ack::Handled { outcome, .. } => (COMMAND_EVENT, outcome),
            Ack::Stopped { .. } => (COMMAND_STOP, Outcome::Continue),
        };
        let (status, detail) = match outcome {
            Outcome::Continue => (STATUS_CONTINUE, 0),
            Outcome::Exit => (STATUS_EXIT, 0),
            Outcome::Raised(code) => (STATUS_RAISED, code),
        };
        Self {
            kind,
            slot: instance.slot as u8,
            status,
            reserved: 0,
            generation: instance.generation,
            seq: ack.seq(),
            detail,
        }
    }
}

impl RawAck {
    pub fn decode(self) -> Result<Ack, AbiError> {
        let instance = instance(self.slot, self.generation)?;
        let seq = seq(self.seq)?;
        if self.reserved != 0 {
            return Err(AbiError::Reserved);
        }
        let outcome = match (self.status, self.detail) {
            (STATUS_CONTINUE, 0) => Outcome::Continue,
            (STATUS_EXIT, 0) => Outcome::Exit,
            (STATUS_RAISED, code) => Outcome::Raised(code),
            (STATUS_CONTINUE | STATUS_EXIT, _) => return Err(AbiError::Reserved),
            (status, _) => return Err(AbiError::Status(status)),
        };
        match self.kind {
            COMMAND_LAUNCH => Ok(Ack::Launched {
                instance,
                seq,
                outcome,
            }),
            COMMAND_EVENT => Ok(Ack::Handled {
                instance,
                seq,
                outcome,
            }),
            COMMAND_STOP if outcome == Outcome::Continue => Ok(Ack::Stopped { instance, seq }),
            COMMAND_STOP => Err(AbiError::Status(self.status)),
            kind => Err(AbiError::Kind(kind)),
        }
    }
}

fn instance(slot: u8, generation: u32) -> Result<InstanceId, AbiError> {
    let slot = Slot::from_raw(slot).ok_or(AbiError::Slot(slot))?;
    if generation == 0 {
        return Err(AbiError::Generation);
    }
    Ok(InstanceId { slot, generation })
}

fn seq(seq: u32) -> Result<u32, AbiError> {
    if seq == 0 {
        return Err(AbiError::Seq);
    }
    Ok(seq)
}
