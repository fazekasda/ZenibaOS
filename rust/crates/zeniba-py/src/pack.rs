//! Values as a module sends them to another program: a walk over a value of
//! Python, and the value that such a walk was made of. Neither recurses.

use core::num::NonZeroU64;

use crate::bind::Py;
use crate::dict::Stretch;
use crate::heap::Kind;
use crate::string::{self, Text};
use crate::{Error, Fault, Refused, Value, dict, float, int, list, seq};

/// Containers inside one another, counting the outermost.
pub const DEPTH: usize = 8;
/// Entries of dictionaries that one walk looks at, deleted ones included, all
/// the dictionaries of the value together and one that is there twice as often.
/// The walk is one step, and a dictionary that had many keys keeps their places.
const ENTRIES: usize = 1024;

/// One step through a value. A container is its `List` or `Dict`, what it
/// holds, then `End`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Node<'a> {
    None,
    Bool(bool),
    Int(i64),
    Float(f64),
    Str(&'a str),
    Bytes(&'a [u8]),
    List(u16),
    Dict(u16),
    Key(&'a str),
    End,
    /// A handle, as a walk finds it, with no number once it is closed.
    Handle {
        kind: u16,
        number: Option<NonZeroU64>,
    },
    /// A value that was made before, which a builder takes as it is.
    Made(Value),
}

#[derive(Clone, Copy)]
struct Open {
    container: Value,
    position: usize,
    dict: bool,
}

const CLOSED: Open = Open {
    container: Value::NULL,
    position: 0,
    dict: false,
};

impl Py<'_, '_, '_> {
    /// Gives `each` the steps through `value`. `TypeError` for a value that
    /// cannot be sent, `ValueError` for one nested too deep or too long,
    /// `OverflowError` for an integer beyond 64 bits. `each` refuses what has
    /// no room, which bounds the walk.
    pub fn walk(
        &mut self,
        value: Value,
        longest: usize,
        each: &mut dyn FnMut(Node<'_>) -> bool,
    ) -> Result<(), Fault> {
        let mut open = [CLOSED; DEPTH];
        let mut depth = 0;
        let mut next = Some(value);
        let mut entries = ENTRIES;
        loop {
            if let Some(value) = next.take() {
                let container = self.leaf_or_container(value, longest, each)?;
                if let Some(dict) = container {
                    let Some(level) = open.get_mut(depth) else {
                        return Err(self.raise(Error::Refused(Refused::Value)));
                    };
                    *level = Open {
                        container: value,
                        position: 0,
                        dict,
                    };
                    depth += 1;
                }
            }
            let Some(level) = depth.checked_sub(1).and_then(|at| open.get_mut(at)) else {
                return Ok(());
            };
            let heap = &*self.cx.heap;
            let item = match level.dict {
                true => {
                    let position = level.position;
                    let (found, words) =
                        dict::next_entry_within(heap, level.container, position, entries)?;
                    self.cx.charge(words);
                    // Every place that was looked at, deleted ones too.
                    entries = entries.saturating_sub(words / dict::ENTRY_WORDS);
                    match found {
                        Stretch::Entry(next, key, value) => Some((next, Some(key), value)),
                        Stretch::More(_) => {
                            return Err(self.raise(Error::Refused(Refused::Value)));
                        }
                        Stretch::End => None,
                    }
                }
                false => match seq::items(self.cx.heap, level.container)? {
                    Some((block, len)) if level.position < len => {
                        let item = heap.values(block)?.get(level.position);
                        Some((level.position + 1, None, item.ok_or(Fault::Corrupt)?))
                    }
                    _ => None,
                },
            };
            self.charge(1);
            let Some((position, key, value)) = item else {
                depth -= 1;
                self.give(Node::End, each)?;
                continue;
            };
            level.position = position;
            if let Some(key) = key {
                let Some(Text::Str(key)) = string::text(self.cx.heap, key)? else {
                    return Err(self.raise(Error::WrongArgumentType));
                };
                // Before the check of the text, which reads all of it.
                if key.len() > longest {
                    return Err(self.raise(Error::Refused(Refused::Value)));
                }
                let words = key.len() / 4;
                let key = core::str::from_utf8(key).map_err(|_| Fault::Corrupt)?;
                let taken = each(Node::Key(key));
                self.charge(words);
                if !taken {
                    return Err(self.raise(Error::Refused(Refused::Value)));
                }
            }
            next = Some(value);
        }
    }

    fn give(
        &mut self,
        node: Node<'_>,
        each: &mut dyn FnMut(Node<'_>) -> bool,
    ) -> Result<(), Fault> {
        match each(node) {
            true => Ok(()),
            false => Err(self.raise(Error::Refused(Refused::Value))),
        }
    }

    /// Gives the step of `value`. `Some` for a container, whose items are to
    /// come, and `true` for a `dict`.
    fn leaf_or_container(
        &mut self,
        value: Value,
        longest: usize,
        each: &mut dyn FnMut(Node<'_>) -> bool,
    ) -> Result<Option<bool>, Fault> {
        let heap = &*self.cx.heap;
        let mut container = None;
        let node = if value == Value::NONE {
            Node::None
        } else if value == Value::TRUE || value == Value::FALSE {
            Node::Bool(value == Value::TRUE)
        } else if let Some(text) = string::text(heap, value)? {
            // Before the check of the text, which reads all of it.
            let (Text::Str(all) | Text::Bytes(all)) = text;
            if all.len() > longest {
                return Err(self.raise(Error::Refused(Refused::Value)));
            }
            match text {
                Text::Str(bytes) => {
                    Node::Str(core::str::from_utf8(bytes).map_err(|_| Fault::Corrupt)?)
                }
                Text::Bytes(bytes) => Node::Bytes(bytes),
            }
        } else if int::is_int(heap, value)? {
            match int::to_i64(heap, value)? {
                Some(number) => Node::Int(number),
                None => return Err(self.raise(Error::IntOverflow)),
            }
        } else if float::is_float(heap, value)? {
            Node::Float(f64::from(float::get(heap, value)?))
        } else if let Some((kind, number)) = self.handle_parts(value)? {
            Node::Handle { kind, number }
        } else if let Some((_, len)) = seq::items(heap, value)? {
            container = Some(false);
            let len = u16::try_from(len);
            Node::List(len.map_err(|_| self.raise(Error::Refused(Refused::Value)))?)
        } else if value.is_reference() && heap.kind(value)? == Kind::Dict {
            container = Some(true);
            let len = u16::try_from(dict::len(heap, value)?);
            Node::Dict(len.map_err(|_| self.raise(Error::Refused(Refused::Value)))?)
        } else {
            return Err(self.raise(Error::WrongArgumentType));
        };
        let words = match node {
            Node::Str(text) => text.len() / 4,
            Node::Bytes(bytes) => bytes.len() / 4,
            _ => 1,
        };
        let taken = each(node);
        self.charge(words);
        match taken {
            true => Ok(container),
            false => Err(self.raise(Error::Refused(Refused::Value))),
        }
    }

    /// The value of the steps that `next` gives, of which there is one whole
    /// value. Nothing is collected until it is returned.
    pub fn build<'n>(
        &mut self,
        next: &mut dyn FnMut() -> Option<Node<'n>>,
    ) -> Result<Value, Fault> {
        // A container and the key that waits for its value.
        let mut open = [(Value::NULL, Value::NULL); DEPTH];
        let mut depth: usize = 0;
        loop {
            let node = next().ok_or(Fault::Corrupt)?;
            self.charge(1);
            let value = match node {
                Node::Handle { .. } => return Err(Fault::Corrupt),
                Node::Made(value) => value,
                Node::None => Value::NONE,
                Node::Bool(value) => Value::bool(value),
                Node::Int(value) => int::from_i64(self.cx.heap, value)?,
                Node::Float(value) => float::new(self.cx.heap, value as f32)?,
                Node::Str(text) => self.new_str(text)?,
                Node::Bytes(bytes) => self.new_bytes(bytes)?,
                Node::Key(key) => {
                    let key = self.new_str(key)?;
                    let level = depth.checked_sub(1).and_then(|at| open.get_mut(at));
                    level.ok_or(Fault::Corrupt)?.1 = key;
                    continue;
                }
                Node::List(_) | Node::Dict(_) => {
                    let container = match node {
                        Node::List(_) => list::new_list(self.cx.heap, &[])?,
                        _ => dict::new_dict(self.cx.heap)?,
                    };
                    let level = open.get_mut(depth).ok_or(Fault::Corrupt)?;
                    *level = (container, Value::NULL);
                    depth += 1;
                    continue;
                }
                Node::End => {
                    depth = depth.checked_sub(1).ok_or(Fault::Corrupt)?;
                    open.get(depth).ok_or(Fault::Corrupt)?.0
                }
            };
            let Some(&(container, key)) = depth.checked_sub(1).and_then(|at| open.get(at)) else {
                return Ok(value);
            };
            match key.is_null() {
                true => list::append(self.cx.heap, container, value)?,
                false => dict::set(self.cx.heap, container, key, value)?,
            }
        }
    }
}
