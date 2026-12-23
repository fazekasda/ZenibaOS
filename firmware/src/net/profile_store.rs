// SPDX-License-Identifier: Apache-2.0
//! Reading and committing `/system/wifi.json`: V1 `zeniba_wifi._load`,
//! `_read_retry`, `_read` and `_write`, on top of the profile storage adapter
//! (`firmware/net/profile_vfs.h`, N18). The codec (N17) turns bytes into a
//! record and back. The mutations that pick what to commit (save, select,
//! forget and the strict variants) belong to N20.
//!
//! # Files
//!
//! `wifi.json` holds the saved record. `wifi.new` holds the next one while a
//! commit runs. On FAT a rename onto an existing name first removes the old
//! file, so a commit cut at the wrong moment leaves `wifi.new` alone. It is
//! complete and closed then, and `load` reads it.
//!
//! # Load
//!
//! 1. A volume that is not available is `Unavailable` with its state word.
//! 2. `wifi.json` is read up to three times. A missing file stops the
//!    attempts at once; so does a volume that went away.
//! 3. Only if `wifi.json` does not exist, `wifi.new` is read the same way.
//!    Neither file existing is `Absent`.
//! 4. The bytes go to the codec. A file of more than 2,048 bytes is
//!    malformed.
//!
//! A load never writes. `Loaded::promote` says that the record came from
//! `wifi.new` alone, which the next commit must keep whole.
//!
//! # Commit
//!
//! One adapter transaction:
//!
//! 1. With `promote`, rename `wifi.new` to `wifi.json`. The target does not
//!    exist, so the rename only moves a name. The old record is now safe
//!    before `wifi.new` is truncated.
//! 2. Write the encoded record to `wifi.new`. The adapter flushes and closes.
//! 3. Rename `wifi.new` over `wifi.json`.
//! 4. Read `wifi.json` back once and compare it with what was written.
//!
//! Any failure ends the commit at that step. After a cut at any point, a later
//! mount loads the old record or the new one (see the crash tests).
//!
//! # Differences from V1
//!
//! - The adapter reports `ESTALE` when the volume was detached or reattached
//!   inside the transaction. V1 has no such error; it would see `ENODEV` or an
//!   `OSError` from the FAT driver. Here a stale or missing volume ends the
//!   read attempts at once, as V1's `ENODEV` does.
//! - `EBUSY` or `EINVAL` from `begin` mean a bug in the caller. A load reports
//!   them as an unreadable `wifi.json` without trying a read.
//! - V1 names the error kind by its Python class: `OSError` or
//!   `MemoryError`. The adapter's `ENOMEM` is `MemoryError`, every other
//!   failure `OSError`.
//!
//! # Memory
//!
//! `Store` holds the read buffer, the encode buffer and the codec scratch,
//! about 6.4 KB. Keep it in fixed storage. Each buffer is zeroed after use,
//! as best effort (see `profile`'s erase). Nothing here logs; the summary and
//! the errors carry no SSID and no key.

use core::fmt;
use core::hint::black_box;

use super::profile::{Failure, MAX_BYTES, READ_ATTEMPTS, Record, Source, State, Summary};
use super::profile_codec::{Scratch, decode_into, encode};

/// The two files, as `zpv_name_t`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Name {
    /// `ZPV_FILE`, `wifi.json`.
    File,
    /// `ZPV_TMP`, `wifi.new`.
    Temp,
}

impl Name {
    const fn source(self) -> Source {
        match self {
            Self::File => Source::Saved,
            Self::Temp => Source::Temporary,
        }
    }
}

/// The failures of `zpv_result_t`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum VfsError {
    /// `ZPV_ENOENT`
    NotFound,
    /// `ZPV_EIO`
    Io,
    /// `ZPV_ENODEV`
    NoDevice,
    /// `ZPV_ESTALE`
    Stale,
    /// `ZPV_EBUSY`
    Busy,
    /// `ZPV_ENOMEM`
    NoMemory,
    /// `ZPV_EINVAL`
    Invalid,
}

impl VfsError {
    /// The volume is gone: no more attempts.
    const fn gone(self) -> bool {
        matches!(self, Self::NoDevice | Self::Stale)
    }

    /// V1's `type(err).__name__`.
    const fn kind(self) -> &'static str {
        match self {
            Self::NoMemory => "MemoryError",
            _ => "OSError",
        }
    }
}

/// The adapter, one call per function of `profile_vfs.h`. The binding keeps
/// the `zpv_txn_t` between `begin` and `end`.
pub trait Volume {
    /// `None` while V1's `zv.public_available()` holds, else the state word of
    /// `zv.public_state()`, such as "released". Fixed text only.
    fn unavailable(&self) -> Option<&'static str>;
    /// `zpv_begin`
    fn begin(&mut self) -> Result<(), VfsError>;
    /// `zpv_end`. Called once after every successful `begin`.
    fn end(&mut self);
    /// `zpv_read` with `cap` = `buf.len()`. Returns the count.
    fn read(&mut self, name: Name, buf: &mut [u8]) -> Result<usize, VfsError>;
    /// `zpv_write`
    fn write(&mut self, name: Name, data: &[u8]) -> Result<(), VfsError>;
    /// `zpv_rename`
    fn rename(&mut self, from: Name, to: Name) -> Result<(), VfsError>;
}

/// What `load` found.
pub struct Loaded {
    /// The record, when the summary's state is `Ok`.
    pub record: Option<Record>,
    pub summary: Summary,
    /// The record came from `wifi.new` alone. Pass this to `commit`.
    pub promote: bool,
}

impl fmt::Debug for Loaded {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Loaded")
            .field("record", &self.record)
            .field("state", &self.summary.state())
            .field("promote", &self.promote)
            .finish()
    }
}

/// What `load_into` found, without the record.
#[derive(Debug)]
pub struct Found {
    pub summary: Summary,
    /// As `Loaded::promote`.
    pub promote: bool,
}

/// Why a commit failed. V1 raises `OSError` with the same number, or
/// `MemoryError`. Whatever the step, the files then hold the old record or
/// the new one.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum CommitError {
    /// The volume is not available, or went away: V1's `OSError(ENODEV)`.
    Unavailable,
    /// A step failed with this error.
    Vfs(VfsError),
    /// `wifi.json` read back differs from what was written: V1's
    /// `OSError(EIO)`.
    Mismatch,
}

impl CommitError {
    /// V1's `errno`, or `None` for `MemoryError`.
    pub const fn errno(self) -> Option<i32> {
        match self {
            Self::Unavailable | Self::Vfs(VfsError::NoDevice | VfsError::Stale) => Some(19),
            Self::Vfs(VfsError::NotFound) => Some(2),
            Self::Vfs(VfsError::NoMemory) => None,
            Self::Vfs(VfsError::Invalid) => Some(22),
            Self::Vfs(VfsError::Busy) => Some(16),
            Self::Vfs(VfsError::Io) | Self::Mismatch => Some(5),
        }
    }
}

/// One file read to its end, attempted up to `READ_ATTEMPTS` times.
enum Read {
    Data(usize),
    Absent,
    Gone,
    Failed(VfsError),
}

/// Buffers for loads and commits. About 6.4 KB; keep it in fixed storage.
pub struct Store {
    /// One byte more than `MAX_BYTES`, to see an oversized file.
    read: [u8; MAX_BYTES + 1],
    out: [u8; MAX_BYTES],
    scratch: Scratch,
}

impl Store {
    pub const fn new() -> Self {
        Self {
            read: [0; MAX_BYTES + 1],
            out: [0; MAX_BYTES],
            scratch: Scratch::new(),
        }
    }

    /// V1 `_load`. Never writes, never fails: every problem is in the summary.
    pub fn load(&mut self, volume: &mut impl Volume) -> Loaded {
        let mut record = Record::empty();
        let Found { summary, promote } = self.load_into(volume, &mut record);
        Loaded {
            record: (summary.state() == State::Ok).then_some(record),
            summary,
            promote,
        }
    }

    /// `load` into a record of the caller, which is empty unless the summary's
    /// state is `Ok`.
    pub fn load_into(&mut self, volume: &mut impl Volume, record: &mut Record) -> Found {
        record.clear();
        let found = self.load_inner(volume, record);
        self.erase();
        found
    }

    fn load_inner(&mut self, volume: &mut impl Volume, record: &mut Record) -> Found {
        if let Some(state) = volume.unavailable() {
            return failed(Failure::Unavailable(state));
        }
        match volume.begin() {
            Ok(()) => {}
            Err(e) if e.gone() => return failed(Failure::Unavailable("not mounted")),
            Err(e) => return failed(Failure::Unreadable(Source::Saved, e.kind())),
        }
        let mut name = Name::File;
        let mut read = self.read_retry(volume, name);
        if let Read::Absent = read {
            name = Name::Temp;
            read = self.read_retry(volume, name);
        }
        volume.end();
        let source = name.source();
        let len = match read {
            Read::Data(len) => len,
            Read::Absent => return failed(Failure::Absent),
            Read::Gone => return failed(Failure::Unavailable("not mounted")),
            Read::Failed(e) => return failed(Failure::Unreadable(source, e.kind())),
        };
        let data = self.read.get(..len).unwrap_or(&[]);
        match decode_into(data, &mut self.scratch, record) {
            Ok(()) => Found {
                summary: Summary::loaded(record, source),
                promote: source == Source::Temporary,
            },
            Err(reason) => failed(Failure::Malformed(source, reason)),
        }
    }

    /// V1 `_read_retry`.
    fn read_retry(&mut self, volume: &mut impl Volume, name: Name) -> Read {
        let mut last = VfsError::Io;
        for _ in 0..READ_ATTEMPTS {
            match volume.read(name, &mut self.read) {
                Ok(len) if len <= self.read.len() => return Read::Data(len),
                // An adapter that reports more than it can hold is broken.
                Ok(_) => last = VfsError::Io,
                Err(VfsError::NotFound) => return Read::Absent,
                Err(e) if e.gone() => return Read::Gone,
                Err(e) => last = e,
            }
        }
        Read::Failed(last)
    }

    /// V1 `_write` followed by `_commit`'s summary. `promote` is
    /// `Loaded::promote` of the load this record was built on.
    pub fn commit(
        &mut self,
        volume: &mut impl Volume,
        record: &Record,
        promote: bool,
    ) -> Result<Summary, CommitError> {
        let result = self.commit_inner(volume, record, promote);
        self.erase();
        result.map(|()| Summary::loaded(record, Source::Saved))
    }

    fn commit_inner(
        &mut self,
        volume: &mut impl Volume,
        record: &Record,
        promote: bool,
    ) -> Result<(), CommitError> {
        let len = encode(record, &mut self.out);
        if volume.unavailable().is_some() {
            return Err(CommitError::Unavailable);
        }
        volume.begin().map_err(step)?;
        let result = self.sequence(volume, len, promote);
        volume.end();
        result
    }

    fn sequence(
        &mut self,
        volume: &mut impl Volume,
        len: usize,
        promote: bool,
    ) -> Result<(), CommitError> {
        let data = self.out.get(..len).unwrap_or(&[]);
        if promote {
            volume.rename(Name::Temp, Name::File).map_err(step)?;
        }
        volume.write(Name::Temp, data).map_err(step)?;
        volume.rename(Name::Temp, Name::File).map_err(step)?;
        let back = volume.read(Name::File, &mut self.read).map_err(step)?;
        match self.read.get(..back) {
            Some(read) if read == data => Ok(()),
            _ => Err(CommitError::Mismatch),
        }
    }

    /// Zero the buffers. Best effort, as `profile`'s erase.
    pub fn erase(&mut self) {
        self.read.fill(0);
        self.out.fill(0);
        black_box(&*self);
    }
}

impl Default for Store {
    fn default() -> Self {
        Self::new()
    }
}

impl Drop for Store {
    fn drop(&mut self) {
        self.erase();
    }
}

impl fmt::Debug for Store {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Store(..)")
    }
}

fn failed(failure: Failure) -> Found {
    Found {
        summary: Summary::failed(failure),
        promote: false,
    }
}

fn step(e: VfsError) -> CommitError {
    if e.gone() {
        CommitError::Unavailable
    } else {
        CommitError::Vfs(e)
    }
}

#[cfg(test)]
mod tests {
    //! The fake volume below is a model of the FAT file system under the
    //! adapter. It counts durable steps, so a test can cut power after any
    //! of them and mount the surviving files again, as the S06 fixtures do
    //! with a second FAT mount of the raw flash. All SSIDs and keys are
    //! synthetic.

    use super::*;
    use crate::net::profile_codec::decode;
    use std::collections::VecDeque;
    use std::format;
    use std::string::String;
    use std::vec::Vec;

    const SECTOR: usize = 512;

    #[derive(Copy, Clone, Debug, Eq, PartialEq)]
    enum Call {
        Begin,
        End,
        Read(Name),
        Write(Name),
        Rename(Name, Name),
    }

    /// When the directory entry gets the new size.
    #[derive(Copy, Clone, Debug, Eq, PartialEq)]
    enum Order {
        /// As FatFs does: the data sectors first, the size at close. A cut
        /// before close leaves an empty file.
        DataFirst,
        /// Worst case: the size first, then each sector, each torn in half
        /// before it is whole. A cut leaves zeros or a torn sector.
        SizeFirst,
    }

    struct Fake {
        files: [Option<Vec<u8>>; 2],
        state: Option<&'static str>,
        /// Failures for the next calls of a kind, in order.
        faults: VecDeque<(Call, VfsError)>,
        calls: Vec<Call>,
        /// Durable steps left before power is cut. `None`: no cut.
        budget: Option<usize>,
        order: Order,
        /// The size reported by a read, for broken adapters.
        lie: Option<usize>,
        /// Bytes flipped in the next write, after it reports success.
        corrupt: bool,
    }

    fn slot(name: Name) -> usize {
        match name {
            Name::File => 0,
            Name::Temp => 1,
        }
    }

    impl Fake {
        fn mount(file: Option<&[u8]>, temp: Option<&[u8]>) -> Self {
            Self {
                files: [file.map(<[u8]>::to_vec), temp.map(<[u8]>::to_vec)],
                state: None,
                faults: VecDeque::new(),
                calls: Vec::new(),
                budget: None,
                order: Order::DataFirst,
                lie: None,
                corrupt: false,
            }
        }

        /// A second mount of what is on the flash now.
        fn remount(&self) -> Self {
            Self::mount(self.files[0].as_deref(), self.files[1].as_deref())
        }

        fn fail(mut self, call: Call, e: VfsError, times: usize) -> Self {
            for _ in 0..times {
                self.faults.push_back((call, e));
            }
            self
        }

        fn fault(&mut self, call: Call) -> Result<(), VfsError> {
            if let Some(i) = self.faults.iter().position(|(c, _)| *c == call) {
                let (_, e) = self.faults.remove(i).unwrap();
                return Err(e);
            }
            Ok(())
        }

        /// One durable step. False once power is cut.
        fn step(&mut self) -> bool {
            match &mut self.budget {
                None => true,
                Some(0) => false,
                Some(n) => {
                    *n -= 1;
                    true
                }
            }
        }

        fn cut(&self) -> bool {
            self.budget == Some(0)
        }
    }

    impl Volume for Fake {
        fn unavailable(&self) -> Option<&'static str> {
            self.state
        }

        fn begin(&mut self) -> Result<(), VfsError> {
            self.calls.push(Call::Begin);
            self.fault(Call::Begin)
        }

        fn end(&mut self) {
            self.calls.push(Call::End);
        }

        fn read(&mut self, name: Name, buf: &mut [u8]) -> Result<usize, VfsError> {
            self.calls.push(Call::Read(name));
            self.fault(Call::Read(name))?;
            if self.cut() {
                return Err(VfsError::Io);
            }
            let data = self.files[slot(name)].as_ref().ok_or(VfsError::NotFound)?;
            let len = data.len().min(buf.len());
            buf[..len].copy_from_slice(&data[..len]);
            Ok(self.lie.unwrap_or(len))
        }

        fn write(&mut self, name: Name, data: &[u8]) -> Result<(), VfsError> {
            self.calls.push(Call::Write(name));
            self.fault(Call::Write(name))?;
            let i = slot(name);
            if !self.step() {
                return Err(VfsError::Io);
            }
            self.files[i] = Some(Vec::new());
            match self.order {
                Order::DataFirst => {
                    for _ in data.chunks(SECTOR) {
                        // Sectors without a size: not visible.
                        if !self.step() {
                            return Err(VfsError::Io);
                        }
                    }
                    if !self.step() {
                        return Err(VfsError::Io);
                    }
                    self.files[i] = Some(data.to_vec());
                }
                Order::SizeFirst => {
                    if !self.step() {
                        return Err(VfsError::Io);
                    }
                    self.files[i] = Some(std::vec![0; data.len()]);
                    for (n, sector) in data.chunks(SECTOR).enumerate() {
                        let at = n * SECTOR;
                        let half = sector.len().div_ceil(2);
                        if !self.step() {
                            return Err(VfsError::Io);
                        }
                        self.files[i].as_mut().unwrap()[at..at + half]
                            .copy_from_slice(&sector[..half]);
                        if !self.step() {
                            return Err(VfsError::Io);
                        }
                        self.files[i].as_mut().unwrap()[at..at + sector.len()]
                            .copy_from_slice(sector);
                    }
                }
            }
            if self.corrupt {
                self.corrupt = false;
                if let Some(byte) = self.files[i].as_mut().unwrap().last_mut() {
                    *byte ^= 1;
                }
            }
            Ok(())
        }

        fn rename(&mut self, from: Name, to: Name) -> Result<(), VfsError> {
            self.calls.push(Call::Rename(from, to));
            self.fault(Call::Rename(from, to))?;
            if self.cut() {
                return Err(VfsError::Io);
            }
            if self.files[slot(from)].is_none() {
                return Err(VfsError::NotFound);
            }
            if self.files[slot(to)].is_some() {
                // vfs_fat.c removes the target first, as its own step.
                if !self.step() {
                    return Err(VfsError::Io);
                }
                self.files[slot(to)] = None;
            }
            if !self.step() {
                return Err(VfsError::Io);
            }
            self.files[slot(to)] = self.files[slot(from)].take();
            Ok(())
        }
    }

    fn rec(json: &str) -> Record {
        decode(json.as_bytes(), &mut Scratch::new()).unwrap()
    }

    fn old() -> Record {
        rec(r#"{"v":1,"selected":"lab-a","networks":[{"ssid":"lab-a","key":"synthetic-old-1"}]}"#)
    }

    /// Larger than one sector, so writes span several: every `"` of the
    /// 63-character keys is escaped on the way out.
    fn new() -> Record {
        let key = "\\\"".repeat(62) + "n";
        rec(&format!(
            r#"{{"v":1,"selected":"lab-d","networks":[
            {{"ssid":"{a}","key":"{key}"}},{{"ssid":"{b}","key":"{key}"}},
            {{"ssid":"{c}","key":"{key}"}},{{"ssid":"lab-d","key":"{key}"}}]}}"#,
            a = "a".repeat(32),
            b = "b".repeat(32),
            c = "c".repeat(32),
        ))
    }

    fn bytes(record: &Record) -> Vec<u8> {
        let mut out = [0; MAX_BYTES];
        let len = encode(record, &mut out);
        out[..len].to_vec()
    }

    fn load(fake: &mut Fake) -> Loaded {
        Store::new().load(fake)
    }

    fn reason(loaded: &Loaded) -> String {
        format!("{}", loaded.summary.reason())
    }

    fn reads(fake: &Fake, name: Name) -> usize {
        fake.calls
            .iter()
            .filter(|c| **c == Call::Read(name))
            .count()
    }

    fn no_writes(fake: &Fake) -> bool {
        fake.calls
            .iter()
            .all(|c| !matches!(c, Call::Write(_) | Call::Rename(..)))
    }

    // ---- load: V1 _load and _read_retry ----

    #[test]
    fn absent_when_neither_file_exists() {
        // V1 test wifi_storage "no Wi-Fi file".
        let mut fake = Fake::mount(None, None);
        let loaded = load(&mut fake);
        assert_eq!(loaded.summary.state(), State::Absent);
        assert_eq!(reason(&loaded), "no /system/wifi.json");
        assert!(loaded.record.is_none() && !loaded.promote);
        assert_eq!(
            fake.calls,
            [
                Call::Begin,
                Call::Read(Name::File),
                Call::Read(Name::Temp),
                Call::End
            ]
        );
    }

    #[test]
    fn saved_file_loads_without_reason() {
        let data = bytes(&old());
        let mut fake = Fake::mount(Some(&data), Some(b"ignored"));
        let loaded = load(&mut fake);
        assert_eq!(loaded.summary.state(), State::Ok);
        assert_eq!(loaded.summary.source(), Some(Source::Saved));
        assert!(loaded.summary.reason().is_empty() && !loaded.promote);
        assert_eq!(bytes(loaded.record.as_ref().unwrap()), data);
        assert_eq!(reads(&fake, Name::Temp), 0);
        assert!(no_writes(&fake));
    }

    #[test]
    fn temporary_alone_loads_and_asks_for_promotion() {
        // V1: "an interrupted save left only wifi.new".
        let data = bytes(&old());
        let mut fake = Fake::mount(None, Some(&data));
        let loaded = load(&mut fake);
        assert_eq!(loaded.summary.state(), State::Ok);
        assert_eq!(loaded.summary.source(), Some(Source::Temporary));
        assert_eq!(reason(&loaded), "an interrupted save left only wifi.new");
        assert!(loaded.promote);
        assert!(no_writes(&fake));
    }

    #[test]
    fn malformed_saved_file_does_not_fall_back() {
        // Only a missing wifi.json makes V1 read wifi.new.
        let mut fake = Fake::mount(Some(b"{"), Some(&bytes(&old())));
        let loaded = load(&mut fake);
        assert_eq!(loaded.summary.state(), State::Malformed);
        assert_eq!(reason(&loaded), "wifi.json: not JSON");
        assert_eq!(reads(&fake, Name::Temp), 0);
    }

    #[test]
    fn malformed_temporary_names_its_source() {
        let mut fake = Fake::mount(None, Some(br#"{"v":2}"#));
        let loaded = load(&mut fake);
        assert_eq!(loaded.summary.source(), Some(Source::Temporary));
        assert_eq!(reason(&loaded), "wifi.new: v is not 1");
        assert!(!loaded.promote);
    }

    #[test]
    fn size_limit_at_2048_bytes() {
        let body = bytes(&old());
        for (len, ok) in [
            (MAX_BYTES - 1, true),
            (MAX_BYTES, true),
            (MAX_BYTES + 1, false),
        ] {
            let mut data = body.clone();
            data.resize(len, b' ');
            let loaded = load(&mut Fake::mount(Some(&data), None));
            if ok {
                assert_eq!(loaded.summary.state(), State::Ok, "{len}");
            } else {
                assert_eq!(reason(&loaded), "wifi.json larger than 2048 bytes");
            }
        }
        // A file far larger is read to the cap only.
        let mut fake = Fake::mount(Some(&std::vec![b' '; 10_000]), None);
        assert_eq!(reason(&load(&mut fake)), "wifi.json larger than 2048 bytes");
    }

    #[test]
    fn unavailable_volume_is_not_touched() {
        let mut fake = Fake::mount(Some(&bytes(&old())), None);
        fake.state = Some("released");
        let loaded = load(&mut fake);
        assert_eq!(loaded.summary.state(), State::Unavailable);
        assert_eq!(reason(&loaded), "public volume released");
        assert!(fake.calls.is_empty());
    }

    #[test]
    fn missing_volume_at_begin_is_unavailable() {
        for e in [VfsError::NoDevice, VfsError::Stale] {
            let mut fake = Fake::mount(None, None).fail(Call::Begin, e, 1);
            let loaded = load(&mut fake);
            assert_eq!(reason(&loaded), "public volume not mounted");
            assert_eq!(fake.calls, [Call::Begin]);
        }
    }

    #[test]
    fn begin_refused_is_unreadable_without_reads() {
        for e in [VfsError::Busy, VfsError::Invalid] {
            let mut fake = Fake::mount(None, None).fail(Call::Begin, e, 1);
            let loaded = load(&mut fake);
            assert_eq!(
                reason(&loaded),
                "wifi.json unreadable after 3 attempts (OSError)"
            );
            assert_eq!(fake.calls, [Call::Begin]);
        }
    }

    #[test]
    fn three_read_attempts() {
        // V1 READ_ATTEMPTS: failures one below, at and above the limit.
        let data = bytes(&old());
        for failures in 0..=4 {
            let mut fake =
                Fake::mount(Some(&data), None).fail(Call::Read(Name::File), VfsError::Io, failures);
            let loaded = load(&mut fake);
            if failures < 3 {
                assert_eq!(loaded.summary.state(), State::Ok, "{failures}");
                assert_eq!(reads(&fake, Name::File), failures + 1);
            } else {
                assert_eq!(
                    reason(&loaded),
                    "wifi.json unreadable after 3 attempts (OSError)"
                );
                assert_eq!(reads(&fake, Name::File), 3);
                assert_eq!(reads(&fake, Name::Temp), 0);
            }
            assert_eq!(fake.calls.last(), Some(&Call::End));
        }
    }

    #[test]
    fn last_error_names_the_kind() {
        let mut fake = Fake::mount(Some(b"{}"), None)
            .fail(Call::Read(Name::File), VfsError::Io, 2)
            .fail(Call::Read(Name::File), VfsError::NoMemory, 1);
        assert_eq!(
            reason(&load(&mut fake)),
            "wifi.json unreadable after 3 attempts (MemoryError)"
        );
        let mut fake = Fake::mount(Some(b"{}"), None)
            .fail(Call::Read(Name::File), VfsError::NoMemory, 2)
            .fail(Call::Read(Name::File), VfsError::Io, 1);
        assert_eq!(
            reason(&load(&mut fake)),
            "wifi.json unreadable after 3 attempts (OSError)"
        );
    }

    #[test]
    fn temporary_gets_its_own_attempts() {
        let data = bytes(&old());
        let mut fake = Fake::mount(None, Some(&data)).fail(Call::Read(Name::Temp), VfsError::Io, 2);
        assert_eq!(load(&mut fake).summary.state(), State::Ok);
        assert_eq!(reads(&fake, Name::Temp), 3);
        let mut fake = Fake::mount(None, Some(&data)).fail(Call::Read(Name::Temp), VfsError::Io, 3);
        assert_eq!(
            reason(&load(&mut fake)),
            "wifi.new unreadable after 3 attempts (OSError)"
        );
    }

    #[test]
    fn errors_then_missing_file_is_absent() {
        // V1 returns ENOENT from any attempt at once.
        let mut fake = Fake::mount(None, None).fail(Call::Read(Name::File), VfsError::Io, 2);
        assert_eq!(load(&mut fake).summary.state(), State::Absent);
        assert_eq!(reads(&fake, Name::File), 3);
    }

    #[test]
    fn volume_gone_stops_the_attempts() {
        for name in [Name::File, Name::Temp] {
            for e in [VfsError::NoDevice, VfsError::Stale] {
                let mut fake = Fake::mount(None, None).fail(Call::Read(name), e, 1);
                let loaded = load(&mut fake);
                assert_eq!(reason(&loaded), "public volume not mounted");
                assert_eq!(reads(&fake, name), 1);
                assert_eq!(fake.calls.last(), Some(&Call::End));
            }
        }
    }

    #[test]
    fn oversized_count_from_adapter_is_an_error() {
        let mut fake = Fake::mount(Some(b"{}"), None);
        fake.lie = Some(MAX_BYTES + 2);
        assert_eq!(load(&mut fake).summary.state(), State::Unreadable);
    }

    // ---- commit: V1 _write ----

    #[test]
    fn commit_sequence() {
        let mut fake = Fake::mount(Some(&bytes(&old())), None);
        let summary = Store::new().commit(&mut fake, &new(), false).unwrap();
        assert_eq!(summary.source(), Some(Source::Saved));
        assert_eq!(summary.networks().count(), 4);
        assert_eq!(
            fake.calls,
            [
                Call::Begin,
                Call::Write(Name::Temp),
                Call::Rename(Name::Temp, Name::File),
                Call::Read(Name::File),
                Call::End,
            ]
        );
        assert_eq!(fake.files, [Some(bytes(&new())), None]);
    }

    #[test]
    fn promote_renames_before_the_write() {
        let mut fake = Fake::mount(None, Some(&bytes(&old())));
        let loaded = load(&mut fake);
        let mut fake = fake.remount();
        Store::new()
            .commit(&mut fake, &new(), loaded.promote)
            .unwrap();
        assert_eq!(
            fake.calls,
            [
                Call::Begin,
                Call::Rename(Name::Temp, Name::File),
                Call::Write(Name::Temp),
                Call::Rename(Name::Temp, Name::File),
                Call::Read(Name::File),
                Call::End,
            ]
        );
        assert_eq!(fake.files, [Some(bytes(&new())), None]);
    }

    #[test]
    fn commit_to_unavailable_volume_does_nothing() {
        let mut fake = Fake::mount(None, None);
        fake.state = Some("released");
        let e = Store::new().commit(&mut fake, &new(), false).unwrap_err();
        assert_eq!((e, e.errno()), (CommitError::Unavailable, Some(19)));
        assert!(fake.calls.is_empty());
    }

    #[test]
    fn each_failed_step_ends_the_commit() {
        let steps = [
            Call::Rename(Name::Temp, Name::File),
            Call::Write(Name::Temp),
            Call::Rename(Name::Temp, Name::File),
            Call::Read(Name::File),
        ];
        let errors = [
            (VfsError::Io, CommitError::Vfs(VfsError::Io), Some(5)),
            (
                VfsError::NoMemory,
                CommitError::Vfs(VfsError::NoMemory),
                None,
            ),
            (VfsError::NoDevice, CommitError::Unavailable, Some(19)),
            (VfsError::Stale, CommitError::Unavailable, Some(19)),
        ];
        for at in 0..steps.len() {
            for (e, want, errno) in errors {
                let mut fake = Fake::mount(None, Some(&bytes(&old())));
                let mut seen = 0;
                let mut store = Store::new();
                // Fail the `at`-th file call; the first rename is the promotion.
                let result = {
                    struct Nth<'a> {
                        inner: &'a mut Fake,
                        at: usize,
                        n: usize,
                        e: VfsError,
                    }
                    impl Nth<'_> {
                        fn hit(&mut self) -> Result<(), VfsError> {
                            let now = self.n;
                            self.n += 1;
                            if now == self.at { Err(self.e) } else { Ok(()) }
                        }
                    }
                    impl Volume for Nth<'_> {
                        fn unavailable(&self) -> Option<&'static str> {
                            None
                        }
                        fn begin(&mut self) -> Result<(), VfsError> {
                            self.inner.begin()
                        }
                        fn end(&mut self) {
                            self.inner.end()
                        }
                        fn read(&mut self, n: Name, b: &mut [u8]) -> Result<usize, VfsError> {
                            self.hit()?;
                            self.inner.read(n, b)
                        }
                        fn write(&mut self, n: Name, d: &[u8]) -> Result<(), VfsError> {
                            self.hit()?;
                            self.inner.write(n, d)
                        }
                        fn rename(&mut self, f: Name, t: Name) -> Result<(), VfsError> {
                            self.hit()?;
                            self.inner.rename(f, t)
                        }
                    }
                    let mut nth = Nth {
                        inner: &mut fake,
                        at,
                        n: 0,
                        e,
                    };
                    let r = store.commit(&mut nth, &new(), true);
                    seen += nth.n;
                    r
                };
                let got = result.unwrap_err();
                assert_eq!((got, got.errno()), (want, errno), "step {at}");
                assert_eq!(seen, at + 1, "no step after the failed one");
                assert_eq!(fake.calls.last(), Some(&Call::End));
                // The flash holds the old record or the new one.
                let loaded = load(&mut fake.remount());
                let got = bytes(loaded.record.as_ref().unwrap());
                assert!(got == bytes(&old()) || got == bytes(&new()), "step {at}");
            }
        }
    }

    #[test]
    fn read_back_must_match() {
        let mut fake = Fake::mount(Some(&bytes(&old())), None);
        fake.corrupt = true;
        let e = Store::new().commit(&mut fake, &new(), false).unwrap_err();
        assert_eq!((e, e.errno()), (CommitError::Mismatch, Some(5)));
        let mut fake = Fake::mount(Some(&bytes(&old())), None);
        fake.lie = Some(1);
        let e = Store::new().commit(&mut fake, &new(), false).unwrap_err();
        assert_eq!(e, CommitError::Mismatch);
    }

    #[test]
    fn begin_failure_stops_the_commit() {
        let mut fake = Fake::mount(None, None).fail(Call::Begin, VfsError::Busy, 1);
        let e = Store::new().commit(&mut fake, &new(), false).unwrap_err();
        assert_eq!(e, CommitError::Vfs(VfsError::Busy));
        assert_eq!(fake.calls, [Call::Begin]);
    }

    // ---- crashes, then a second mount ----

    /// Cuts power after every durable step of one commit, for both write
    /// orders, and mounts the flash again. The second mount must load the old
    /// record or the new one; the new one if the commit returned. A commit on
    /// the second mount must then succeed and a third mount load it.
    fn sweep(file: Option<Vec<u8>>, temp: Option<Vec<u8>>, before: Option<Vec<u8>>) -> usize {
        let mut cuts = 0;
        for order in [Order::DataFirst, Order::SizeFirst] {
            for budget in 0.. {
                let mut first = Fake::mount(file.as_deref(), temp.as_deref());
                first.order = order;
                let promote = load(&mut first).promote;
                first.calls.clear();
                first.budget = Some(budget);
                let done = Store::new().commit(&mut first, &new(), promote).is_ok();
                let mut second = first.remount();
                second.order = order;
                let loaded = load(&mut second);
                let got = loaded.record.as_ref().map(bytes);
                let ctx = format!("{order:?} cut after {budget} steps");
                if done {
                    assert_eq!(got, Some(bytes(&new())), "{ctx}");
                } else {
                    assert!(
                        got == before || got == Some(bytes(&new())),
                        "{ctx}: {:?}",
                        loaded.summary.state()
                    );
                }
                let mut store = Store::new();
                store
                    .commit(&mut second, &old(), loaded.promote)
                    .unwrap_or_else(|e| panic!("{ctx}: {e:?}"));
                let third = load(&mut second.remount());
                assert_eq!(third.record.as_ref().map(bytes), Some(bytes(&old())));
                assert!(second.remount().files[1].is_none());
                if done {
                    break;
                }
                cuts += 1;
            }
        }
        cuts
    }

    #[test]
    fn cut_during_commit_over_saved_file() {
        let old = bytes(&old());
        assert!(sweep(Some(old.clone()), None, Some(old)) > 10);
    }

    #[test]
    fn cut_during_commit_over_stale_temporary() {
        // A torn wifi.new next to a whole wifi.json, as an earlier cut leaves.
        let old = bytes(&old());
        let torn = old[..old.len() / 2].to_vec();
        assert!(sweep(Some(old.clone()), Some(torn), Some(old)) > 10);
    }

    #[test]
    fn cut_during_commit_after_interrupted_save() {
        // Only wifi.new: the promotion keeps it whole.
        let old = bytes(&old());
        assert!(sweep(None, Some(old.clone()), Some(old)) > 10);
    }

    #[test]
    fn cut_during_first_commit() {
        assert!(sweep(None, None, None) > 10);
    }

    #[test]
    fn without_promotion_a_cut_loses_the_record() {
        // Why promotion exists: truncating the only record loses it.
        let old = bytes(&old());
        let mut first = Fake::mount(None, Some(&old));
        first.budget = Some(1);
        assert!(Store::new().commit(&mut first, &new(), false).is_err());
        let loaded = load(&mut first.remount());
        assert_eq!(loaded.summary.state(), State::Malformed);
    }

    /// Whole and torn sectors as a second mount may find them, for example
    /// after a USB host write was cut. Each case: what load reports, and that
    /// a commit then leaves a whole record.
    #[test]
    fn torn_sector_fixtures() {
        let whole = bytes(&new());
        assert!(whole.len() > SECTOR);
        let mut zero_tail = whole.clone();
        zero_tail[SECTOR..].fill(0);
        let mut half_sector = whole.clone();
        half_sector[SECTOR + (whole.len() - SECTOR) / 2..].fill(0);
        let prefix = whole[..SECTOR].to_vec();
        let mut garbage = whole.clone();
        garbage[SECTOR..].fill(0xff);
        let damaged: [(&str, Vec<u8>, &str); 5] = [
            ("empty", Vec::new(), "not JSON"),
            ("whole first sector only", prefix, "not JSON"),
            ("zeroed sectors", zero_tail, "not JSON"),
            ("torn sector", half_sector, "not JSON"),
            ("erased sectors", garbage, "not JSON"),
        ];
        for (what, data, why) in &damaged {
            // As wifi.json: malformed, wifi.new is not consulted.
            let mut fake = Fake::mount(Some(data), Some(&bytes(&old())));
            let loaded = load(&mut fake);
            assert_eq!(reason(&loaded), format!("wifi.json: {why}"), "{what}");
            assert!(!loaded.promote);
            // As wifi.new alone: malformed, nothing to promote.
            let mut fake = Fake::mount(None, Some(data));
            let loaded = load(&mut fake);
            assert_eq!(reason(&loaded), format!("wifi.new: {why}"), "{what}");
            assert!(!loaded.promote);
            // N20's ordinary save starts from an empty record and commits.
            Store::new()
                .commit(&mut fake, &old(), loaded.promote)
                .unwrap();
            let after = load(&mut fake.remount());
            assert_eq!(
                after.record.as_ref().map(bytes),
                Some(bytes(&old())),
                "{what}"
            );
            // As a stale wifi.new next to a whole wifi.json: ignored.
            let mut fake = Fake::mount(Some(&bytes(&old())), Some(data));
            assert_eq!(load(&mut fake).summary.state(), State::Ok, "{what}");
        }
        // A whole file padded with zero bytes to the sector end is V1's
        // "NUL ends the input" case and still loads.
        let mut padded = whole.clone();
        padded.resize(whole.len().next_multiple_of(SECTOR), 0);
        assert!(padded.len() <= MAX_BYTES);
        let loaded = load(&mut Fake::mount(Some(&padded), None));
        assert_eq!(loaded.record.as_ref().map(bytes), Some(whole));
    }

    // ---- secrets ----

    #[test]
    fn buffers_are_zeroed_and_debug_has_no_secret() {
        let mut store = Store::new();
        let mut fake = Fake::mount(Some(&bytes(&new())), None);
        let loaded = store.load(&mut fake);
        assert!(store.read.iter().all(|&b| b == 0));
        store.commit(&mut fake, &new(), false).unwrap();
        assert!(store.read.iter().chain(store.out.iter()).all(|&b| b == 0));
        let text = format!("{loaded:?} {store:?} {:?}", CommitError::Mismatch);
        for secret in ["lab-", "\\\"\\\"", "aaaa", "synthetic"] {
            assert!(!text.contains(secret), "{text}");
        }
    }
}
