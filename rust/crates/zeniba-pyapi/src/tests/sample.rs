//! The names are ones that the VM has already.

use crate::py_module;

/// A module with each type of argument.
#[py_module(name = "micropython")]
pub mod micropython {
    use super::super::Output;
    use core::num::NonZeroU64;
    use zeniba_py::Value;
    use zeniba_py::bind::{Buffer, Count, NewBytes, Py, PyResult, Str, Writable};
    use zeniba_py::handle::{Handle, NewHandle};
    use zeniba_py::{Error, Fault};

    /// Whether numbers have a sign.
    #[py_const(name = "signed")]
    const SIGNED: bool = true;

    #[py_const(name = "keys")]
    const KEYS: i32 = -2;

    #[py_const(name = "value")]
    const VALUE: f32 = 0.5;

    #[py_const(name = "little")]
    const LITTLE: &str = "little";

    #[py_const(name = "bytes")]
    const BYTES: &[u8] = b"\x00\x01";

    #[py_enum]
    pub enum Order {
        Little,
        Signed,
    }

    /// A file of the owner.
    #[py_class(kind = 1, name = "file")]
    pub struct File;

    // The memory of the handle is taken before the host opens anything.
    #[py_fn]
    pub fn open(mut py: Py) -> Result<NewHandle<File>, Fault> {
        let handle = py.new_handle::<File>()?;
        py.commit_open(handle, (), |host: &mut Output, ()| {
            host.opened += 1;
            NonZeroU64::new(host.opened).ok_or(Error::IntOverflow)
        })
    }

    /// Fills the buffer with what the file has.
    #[py_method(File, name = "readinto")]
    pub fn file_readinto(py: Py, this: Handle<File>, buffer: Writable) -> Result<Count, Fault> {
        let (host, target) = py.commit_into::<Output>(buffer)?;
        let count = target.len().min(host.pending.len());
        for (to, from) in target.iter_mut().zip(host.pending.drain(..count)) {
            *to = from;
        }
        let _ = this.number();
        Ok(Count(count))
    }

    #[py_getter(File, name = "length")]
    pub fn file_length(mut py: Py, this: Handle<File>) -> Result<Value, Fault> {
        let number = this.number().get();
        let length = py.ask_as::<Output>()?.pending.len() as u64 + number;
        py.value(u32::try_from(length).unwrap_or(u32::MAX))
    }

    /// The sum.
    #[py_fn]
    pub fn add(a: i32, #[py(default = 1)] b: i32) -> i64 {
        i64::from(a) + i64::from(b)
    }

    /// The sum of any number of values that are small integers.
    #[py_fn]
    pub fn sum(rest: &[Value]) -> Result<i64, Error> {
        rest.iter()
            .try_fold(0_i64, |total, value| {
                Some(total + i64::from(value.as_int()?))
            })
            .ok_or(Error::WrongArgumentType)
    }

    // Borrowed from the arena: nothing can be allocated here.
    #[py_fn]
    pub fn count(text: &str, needle: &[u8]) -> u32 {
        let found = text
            .as_bytes()
            .windows(needle.len().max(1))
            .filter(|part| *part == needle)
            .count();
        u32::try_from(found).unwrap_or(u32::MAX)
    }

    #[py_fn]
    pub fn find(text: &str, needle: &str, #[py(default = None)] start: Option<u32>) -> Option<u32> {
        let start = usize::try_from(start.unwrap_or(0)).ok()?;
        let at = text.get(start..)?.find(needle)?;
        u32::try_from(start + at).ok()
    }

    #[py_fn]
    pub fn index(
        data: &[u8],
        #[py(default = 0.0)] scale: f32,
        #[py(default = false)] last: bool,
    ) -> (u32, f32, bool) {
        (u32::try_from(data.len()).unwrap_or(u32::MAX), scale, last)
    }

    #[py_fn]
    pub fn split(
        #[py(default = "a b")] text: &str,
        #[py(default = None)] by: Option<&str>,
    ) -> (&'static str, bool) {
        ("split", text.contains(by.unwrap_or(" ")))
    }

    #[py_fn]
    pub fn get(order: Order) -> u8 {
        match order {
            Order::Little => 0,
            Order::Signed => 1,
        }
    }

    #[py_fn(keywords)]
    pub fn set(#[py(default = 0)] value: i32) -> PyResult<i32> {
        Ok(value)
    }

    #[py_fn(keywords)]
    pub fn update(value: i32, #[py(default = 0)] key: i32) -> PyResult<i64> {
        Ok(i64::from(value) + i64::from(key))
    }

    // Makes values as it goes: it reads the arguments through `py`.
    #[py_fn]
    pub fn join(mut py: Py, first: Str, second: Buffer) -> Result<NewBytes, Fault> {
        let start = py.str(first)?.len();
        let len = start + py.bytes(second)?.len();
        let joined = py.zeroed_bytes(len)?;
        py.copy(&joined, 0, first.into())?;
        py.copy(&joined, start, second)?;
        Ok(joined)
    }

    // Changes something: the host comes last and nothing is made after it.
    #[py_fn]
    pub fn write(py: Py, data: Buffer) -> Result<(), Fault> {
        let (host, bytes) = py.commit_with::<Output, _>(data)?;
        host.written.extend_from_slice(bytes);
        Ok(())
    }

    // Two arguments are handed over together.
    #[py_fn]
    pub fn send(py: Py, topic: Str, data: Buffer) -> Result<(), Fault> {
        let (host, (topic, data)) = py.commit_with::<Output, _>((topic, data))?;
        host.written.extend_from_slice(topic.as_bytes());
        host.written.extend_from_slice(data);
        Ok(())
    }

    // Asks about a path, which lies in the arena.
    #[py_fn]
    pub fn rfind(mut py: Py, path: Str) -> Result<Value, Fault> {
        let (host, path) = py.ask_with::<Output, _>(path)?;
        let size = host.size(path);
        py.value(size)
    }

    // Asks for a length, takes the memory and only then lets the host write.
    #[py_fn]
    pub fn read(mut py: Py) -> Result<NewBytes, Fault> {
        let len = py.ask_as::<Output>()?.pending.len();
        let bytes = py.zeroed_bytes(len)?;
        let (host, target) = py.commit_filling::<Output>(&bytes)?;
        for (to, from) in target.iter_mut().zip(host.pending.drain(..)) {
            *to = from;
        }
        Ok(bytes)
    }

    // Asks only, so it may make its result afterwards.
    #[py_fn]
    pub fn splitlines(mut py: Py) -> Result<Value, Fault> {
        let now = py.ask_as::<Output>()?.clock;
        py.value((now, true))
    }
}

#[py_module(name = "net")]
pub mod net {
    use super::super::Output;
    use core::num::NonZeroU64;
    use zeniba_py::bind::{Py, Str};
    use zeniba_py::handle::{Handle, NewHandle};
    use zeniba_py::{Error, Fault, Value};

    // A class of another module.
    #[py_class(module = "micropython", name = "file")]
    use super::micropython::File;

    #[py_submodule]
    use super::wifi;

    /// Opens the file of this path.
    #[py_fn]
    pub fn open(mut py: Py, path: Str) -> Result<NewHandle<File>, Fault> {
        let handle = py.new_handle::<File>()?;
        py.commit_open(handle, path, |host: &mut Output, path: &str| {
            host.written.extend_from_slice(path.as_bytes());
            host.opened += 1;
            NonZeroU64::new(host.opened).ok_or(Error::IntOverflow)
        })
    }

    /// As `accept`: a new handle and the name of the peer.
    #[py_fn(name = "start")]
    pub fn accept(mut py: Py, server: Handle<File>) -> Result<Value, Fault> {
        let handle = py.new_handle::<File>()?;
        let name = py.zeroed_bytes(4)?;
        let pair = py.new_pair(&handle, &name)?;
        let from = server.number().get();
        py.commit_open_filling(handle, &name, |host: &mut Output, name: &mut [u8]| {
            name.copy_from_slice(b"peer");
            host.opened += 1;
            NonZeroU64::new(host.opened + from * 100).ok_or(Error::IntOverflow)
        })?;
        Ok(pair)
    }
}

#[py_module(name = "net.wifi")]
pub mod wifi {
    #[py_const(name = "value")]
    const ON: bool = true;
}
