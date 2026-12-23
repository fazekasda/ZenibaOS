// SPDX-License-Identifier: Apache-2.0
//! Changes to the saved Wi-Fi profiles: V1 `zeniba_wifi.save`, `select`,
//! `forget`, `replace`, `edit`, `rekey`, the file half of `forget_network`,
//! `forget_all` and `disable`, and the plan check and post-address save of
//! `join_network`. The store (N19) reads and commits the file; this module
//! picks what to commit.
//!
//! # One mutation, one exclusive borrow
//!
//! Every mutation loads the file, builds the next record and commits it
//! inside one `&mut self` call, as V1 does under `_lock`. A load and its
//! commit cannot be split, so no other change can land between them. That
//! matters most for `promote`: a record read from `wifi.new` alone must be
//! renamed to `wifi.json` before `wifi.new` is reused, and that rename is
//! right only while nothing else has committed since the load. A binding that
//! shares one `Profiles` between cores or callers wraps it in one lock and
//! holds that lock for the whole call, never across two calls.
//!
//! # Ordinary and strict
//!
//! - `save`, `select` and `forget` are V1's ordinary edits. A malformed file
//!   counts as an empty record and is replaced without asking.
//! - `replace`, `edit`, `rekey` and `forget_network` are strict. A malformed
//!   file gives `EditError::Malformed` and nothing is written.
//! - `forget_all` needs `confirm`, and the confirmation also covers a
//!   malformed file.
//! - `check_join` and `save_joined` are strict unless `discard_malformed` is
//!   set, as V1's `join_network(discard_malformed=...)`.
//!
//! In every mode an absent file is an empty record, and an unreadable file or
//! a missing volume refuses the change. An unreadable record is never taken
//! for an empty list.
//!
//! # Error order
//!
//! As in V1: argument checks first (nothing to change, confirmation, SSID
//! then key), then the load (`Unavailable`, `Unreadable`, `Malformed`), then
//! the rules that need the record, then the commit. Nothing is written
//! before the last step, and a failed commit leaves the old record or the new
//! one on the volume (see `profile_store`).
//!
//! # The live link
//!
//! Nothing here touches the radio. A save, select, edit or replace changes
//! the file and the record `selected` returns, which the next reconnect or
//! boot uses. The association and every transfer keep the settings they
//! started with. `forget_network` and `forget_all` return the SSIDs they
//! removed; the caller compares them with the live network and disconnects
//! as V1's `_forget_applied` does. Checking that the caller is system code
//! (V1's `_offline_svc`) is also the binding's job.
//!
//! # Differences from V1
//!
//! - V1 raises `ValueError`, `MalformedError`, `FullError`, `OSError` or
//!   `MemoryError`. Here each is an `EditError` variant; `kind` gives the V1
//!   class and `errno` the number.
//! - V1 type errors, such as an SSID that is not a `str`, are the binding's
//!   job. Arguments here are the bytes MicroPython stores.
//! - `save_joined` checks the SSID and key again. V1's `_poll_trial` does
//!   not, because `join_network` already did; the result is the same.
//!
//! # Memory
//!
//! `Profiles` holds the store (about 6.4 KB) and three records of about
//! 1.2 KB: the last one, the loaded one a mutation starts from and the next
//! one it commits. Keep it in fixed storage. No record passes over the stack:
//! each is decoded or built in its place, and a commit exchanges the next one
//! with the last one.
//!
//! The working records are safe to share because every use of them is inside
//! one `&mut self` call, which nothing can enter twice. Each such call erases
//! both before it returns, also after an error.

use core::fmt;
use core::marker::PhantomData;

use super::profile::{
    Builder, Key, MAX_NETWORKS, Malformed, Network, NetworkProblem, Record, Ssid, State, Summary,
    VERSION, Value,
};
use super::profile_store::{CommitError, Found, Store, VfsError, Volume};

/// Why a mutation wrote nothing, or why its commit failed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum EditError {
    /// The SSID or key argument breaks a rule. V1 `ValueError`.
    Invalid(NetworkProblem),
    /// `edit` with neither a new SSID nor a key. V1 `ValueError`.
    NothingToChange,
    /// `forget_all` without `confirm`. V1 `ValueError`.
    NotConfirmed,
    /// The named network is not saved. V1 `ValueError`.
    NotSaved,
    /// The new SSID belongs to another saved network. V1 `ValueError`.
    AlreadySaved,
    /// `save` of a new network with `MAX_NETWORKS` saved. V1 `ValueError`.
    Full,
    /// A join save of a new network with `MAX_NETWORKS` saved and none named
    /// to replace. V1 `FullError`.
    FullNameOne,
    /// A join save names a network to replace that is not saved. V1
    /// `ValueError`.
    ReplaceNotSaved,
    /// A strict change found a malformed file. V1 `MalformedError`.
    Malformed,
    /// The public volume is not mounted. V1 `OSError(ENODEV)`.
    Unavailable,
    /// Every read attempt failed. V1 `OSError(EIO)`.
    Unreadable,
    /// The commit failed. The volume holds the old record or the new one.
    Commit(CommitError),
    /// The next record broke a record rule. Validated arguments never cause
    /// this; it marks a bug.
    Rejected(Malformed),
}

impl EditError {
    /// The V1 exception class.
    pub const fn kind(self) -> &'static str {
        match self {
            Self::Malformed => "MalformedError",
            Self::FullNameOne => "FullError",
            Self::Unavailable | Self::Unreadable => "OSError",
            Self::Commit(e) => match e.errno() {
                Some(_) => "OSError",
                None => "MemoryError",
            },
            _ => "ValueError",
        }
    }

    /// V1's `errno` for an `OSError`, else `None`.
    pub const fn errno(self) -> Option<i32> {
        match self {
            Self::Unavailable => Some(19),
            Self::Unreadable => Some(5),
            Self::Commit(e) => e.errno(),
            _ => None,
        }
    }
}

/// V1's message. Names the rule, never a value.
impl fmt::Display for EditError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Invalid(problem) => write!(f, "{problem}"),
            Self::NothingToChange => f.write_str("nothing to change"),
            Self::NotConfirmed => f.write_str("forget all needs confirm=True"),
            Self::NotSaved => f.write_str("not a saved network"),
            Self::AlreadySaved => f.write_str("ssid already saved"),
            Self::Full => write!(f, "{MAX_NETWORKS} networks saved; forget one first"),
            Self::FullNameOne => write!(f, "{MAX_NETWORKS} networks saved; name one to replace"),
            Self::ReplaceNotSaved => f.write_str("the network to replace is not saved"),
            Self::Malformed => f.write_str("saved settings malformed; confirm to replace them"),
            Self::Unavailable => f.write_str("public volume not mounted"),
            Self::Unreadable => f.write_str("saved settings unreadable"),
            Self::Commit(CommitError::Mismatch) => f.write_str("read back differs"),
            Self::Commit(CommitError::Unavailable) => f.write_str("public volume not mounted"),
            Self::Commit(CommitError::Vfs(e)) => write!(f, "write failed ({})", vfs_name(*e)),
            Self::Rejected(reason) => write!(f, "{reason}"),
        }
    }
}

const fn vfs_name(e: VfsError) -> &'static str {
    match e {
        VfsError::NotFound => "ENOENT",
        VfsError::Io => "EIO",
        VfsError::NoDevice => "ENODEV",
        VfsError::Stale => "ESTALE",
        VfsError::Busy => "EBUSY",
        VfsError::NoMemory => "ENOMEM",
        VfsError::Invalid => "EINVAL",
    }
}

/// The SSIDs a forget removed, for comparing with the live network.
#[derive(Clone)]
pub struct Gone {
    names: [Option<Ssid>; MAX_NETWORKS],
}

impl Gone {
    const NONE: Self = Self {
        names: [const { None }; MAX_NETWORKS],
    };

    /// Names from a saved record, so each is a valid SSID.
    fn of<'a>(names: impl Iterator<Item = &'a [u8]>) -> Self {
        let mut gone = Self::NONE;
        for (slot, name) in gone.names.iter_mut().zip(names) {
            *slot = Ssid::new(name).ok();
        }
        gone
    }

    /// Whether `ssid` was removed. V1 `_forget_applied`'s test: if the live
    /// network is one of these, disconnect.
    pub fn contains(&self, ssid: &[u8]) -> bool {
        self.names.iter().flatten().any(|s| s.as_bytes() == ssid)
    }

    pub fn len(&self) -> usize {
        self.names.iter().flatten().count()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

impl fmt::Debug for Gone {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Gone({})", self.len())
    }
}

/// What `forget_network` and `forget_all` committed.
#[derive(Clone, Debug)]
pub struct Forgotten {
    pub summary: Summary,
    pub gone: Gone,
}

/// How a mutation treats a malformed file.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Mode {
    /// V1 `_base`: replace it.
    Ordinary,
    /// V1 `_base_strict()`: refuse.
    Strict,
    /// V1 `_base_strict(True)`: the wearer confirmed; replace it.
    Discard,
}

/// One network of the next record, borrowed from the base or the arguments.
#[derive(Copy, Clone)]
struct Entry<'a> {
    ssid: &'a [u8],
    key: &'a [u8],
}

/// The next record, before the builder checks it. Its text belongs to the base
/// (`'r`) or to the arguments (`'a`), which outlive the base's borrow.
struct Plan<'r, 'a: 'r> {
    nets: [Option<Entry<'r>>; MAX_NETWORKS],
    len: usize,
    selected: Option<&'r [u8]>,
    arguments: PhantomData<&'a [u8]>,
}

impl<'r> Plan<'r, '_> {
    fn of(record: Option<&'r Record>) -> Self {
        let mut plan = Self {
            nets: [None; MAX_NETWORKS],
            len: 0,
            selected: None,
            arguments: PhantomData,
        };
        if let Some(record) = record {
            for network in record.networks() {
                plan.push(network.ssid().as_bytes(), network.key().secret());
            }
            plan.selected = record.selected().map(|n| n.ssid().as_bytes());
        }
        plan
    }

    fn find(&self, ssid: &[u8]) -> Option<usize> {
        self.nets
            .iter()
            .take(self.len)
            .position(|e| e.is_some_and(|e| e.ssid == ssid))
    }

    fn has(&self, ssid: &[u8]) -> bool {
        self.find(ssid).is_some()
    }

    /// False when full; callers check first.
    fn push(&mut self, ssid: &'r [u8], key: &'r [u8]) -> bool {
        match self.nets.get_mut(self.len) {
            Some(slot) => {
                *slot = Some(Entry { ssid, key });
                self.len += 1;
                true
            }
            None => false,
        }
    }

    fn set(&mut self, index: usize, ssid: &'r [u8], key: &'r [u8]) {
        if let Some(slot) = self.nets.get_mut(index) {
            *slot = Some(Entry { ssid, key });
        }
    }

    fn key_at(&self, index: usize) -> &'r [u8] {
        match self.nets.get(index) {
            Some(Some(e)) => e.key,
            _ => b"",
        }
    }

    /// Removes `ssid`, keeping the order. False if it was not there.
    fn remove(&mut self, ssid: &[u8]) -> bool {
        let Some(index) = self.find(ssid) else {
            return false;
        };
        for i in index..self.len {
            let next = self.nets.get(i + 1).copied().flatten();
            if let Some(slot) = self.nets.get_mut(i) {
                *slot = next;
            }
        }
        self.len -= 1;
        if self.selected == Some(ssid) {
            self.selected = None;
        }
        true
    }

    /// `remove`, as the forget calls need it.
    fn drop_saved(&mut self, ssid: &[u8]) -> Result<(), EditError> {
        if self.remove(ssid) {
            Ok(())
        } else {
            Err(EditError::NotSaved)
        }
    }

    fn clear(&mut self) {
        self.nets = [None; MAX_NETWORKS];
        self.len = 0;
        self.selected = None;
    }

    fn selects(&self, ssid: &[u8]) -> bool {
        self.selected == Some(ssid)
    }

    /// V1 `_place`: a saved `ssid` gets the new key in place; a new one takes
    /// the place of `replace` if given, else it is added.
    fn place(
        &mut self,
        ssid: &'r [u8],
        key: &'r [u8],
        replace: Option<&[u8]>,
    ) -> Result<(), EditError> {
        if let Some(i) = self.find(ssid) {
            self.set(i, ssid, key);
            return Ok(());
        }
        if let Some(old) = replace {
            let i = self.find(old).ok_or(EditError::ReplaceNotSaved)?;
            if self.selects(old) {
                self.selected = None;
            }
            self.set(i, ssid, key);
            return Ok(());
        }
        if !self.push(ssid, key) {
            return Err(EditError::FullNameOne);
        }
        Ok(())
    }

    fn build_on(&self, record: &mut Record) -> Result<(), EditError> {
        let mut builder = Builder::on(record);
        for e in self.nets.iter().take(self.len).flatten() {
            builder.network(Value::Text(e.ssid), Value::Text(e.key));
        }
        let selected = self.selected.map_or(Value::Null, Value::Text);
        builder
            .settle(Some(VERSION), selected)
            .map_err(EditError::Rejected)
    }

    fn gone(&self) -> Gone {
        Gone::of(self.nets.iter().take(self.len).flatten().map(|e| e.ssid))
    }
}

/// V1 `_check`: SSID first, then key.
fn check(ssid: &[u8], key: &[u8]) -> Result<(), EditError> {
    Ssid::check(ssid).map_err(EditError::Invalid)?;
    Key::check(key).map_err(EditError::Invalid)
}

/// The saved profiles: the store, and the record and summary of the last
/// load or commit (V1's `_s["record"]` and `_s["summary"]`). About 10 KB;
/// keep it in fixed storage.
pub struct Profiles {
    store: Store,
    /// Empty if the last load found no record.
    record: Record,
    summary: Option<Summary>,
    /// The record a mutation starts from. Empty between calls.
    base: Record,
    /// The record it commits. Empty between calls.
    next: Record,
}

impl Profiles {
    pub const fn new() -> Self {
        Self {
            store: Store::new(),
            record: Record::empty(),
            summary: None,
            base: Record::empty(),
            next: Record::empty(),
        }
    }

    /// Back to `new` in place, with every buffer erased.
    pub fn reset(&mut self) {
        self.store.erase();
        self.record.clear();
        self.summary = None;
        self.wipe();
    }

    /// Erases the working records.
    fn wipe(&mut self) {
        self.base.clear();
        self.next.clear();
    }

    /// V1 `load`: reads the file and keeps what it found. Never writes.
    pub fn load(&mut self, volume: &mut impl Volume) -> Summary {
        let found = self.store.load_into(volume, &mut self.record);
        self.summary = Some(found.summary.clone());
        found.summary
    }

    /// V1 `current`: the summary of the last load or commit, loading once if
    /// there was none.
    pub fn current(&mut self, volume: &mut impl Volume) -> Summary {
        match &self.summary {
            Some(summary) => summary.clone(),
            None => self.load(volume),
        }
    }

    /// V1 `selected_config`: the selected network of the last load or commit,
    /// with its key. For the join only.
    pub fn selected(&self) -> Option<&Network> {
        self.record.selected()
    }

    /// V1 `save`. Adds the network, or gives a saved one with the same SSID
    /// the new key in place, and selects it if `select`.
    pub fn save(
        &mut self,
        volume: &mut impl Volume,
        ssid: &[u8],
        key: &[u8],
        select: bool,
    ) -> Result<Summary, EditError> {
        check(ssid, key)?;
        self.change(volume, Mode::Ordinary, |plan| {
            match plan.find(ssid) {
                Some(i) => plan.set(i, ssid, key),
                None => {
                    if !plan.push(ssid, key) {
                        return Err(EditError::Full);
                    }
                }
            }
            if select {
                plan.selected = Some(ssid);
            }
            Ok(())
        })
    }

    /// V1 `select`. `None` selects no network.
    pub fn select(
        &mut self,
        volume: &mut impl Volume,
        ssid: Option<&[u8]>,
    ) -> Result<Summary, EditError> {
        self.change(volume, Mode::Ordinary, |plan| {
            if let Some(ssid) = ssid
                && !plan.has(ssid)
            {
                return Err(EditError::NotSaved);
            }
            plan.selected = ssid;
            Ok(())
        })
    }

    /// V1 `forget`. Forgetting the selected network selects none.
    pub fn forget(&mut self, volume: &mut impl Volume, ssid: &[u8]) -> Result<Summary, EditError> {
        self.change(volume, Mode::Ordinary, |plan| plan.drop_saved(ssid))
    }

    /// V1 `replace`. Strict. Puts `ssid` with `key` in the place of `old`,
    /// selected if `select`. With `ssid` equal to `old` it changes the key.
    pub fn replace(
        &mut self,
        volume: &mut impl Volume,
        old: &[u8],
        ssid: &[u8],
        key: &[u8],
        select: bool,
    ) -> Result<Summary, EditError> {
        check(ssid, key)?;
        self.change(volume, Mode::Strict, |plan| {
            if !plan.has(old) {
                return Err(EditError::NotSaved);
            }
            if ssid != old && plan.has(ssid) {
                return Err(EditError::AlreadySaved);
            }
            plan.place(ssid, key, Some(old))?;
            if select {
                plan.selected = Some(ssid);
            }
            Ok(())
        })
    }

    /// V1 `edit`. Strict. Renames a saved network, gives it a new key, or
    /// both. The selection follows a rename. Nothing is rejoined.
    pub fn edit(
        &mut self,
        volume: &mut impl Volume,
        ssid: &[u8],
        new_ssid: Option<&[u8]>,
        key: Option<&[u8]>,
    ) -> Result<Summary, EditError> {
        if new_ssid.is_none() && key.is_none() {
            return Err(EditError::NothingToChange);
        }
        if let Some(name) = new_ssid {
            Ssid::check(name).map_err(EditError::Invalid)?;
        }
        if let Some(key) = key {
            Key::check(key).map_err(EditError::Invalid)?;
        }
        self.change(volume, Mode::Strict, |plan| {
            let i = plan.find(ssid).ok_or(EditError::NotSaved)?;
            let name = new_ssid.unwrap_or(ssid);
            if name != ssid && plan.has(name) {
                return Err(EditError::AlreadySaved);
            }
            let key = key.unwrap_or(plan.key_at(i));
            plan.set(i, name, key);
            if plan.selects(ssid) {
                plan.selected = Some(name);
            }
            Ok(())
        })
    }

    /// V1 `rekey`: `edit` with a key only.
    pub fn rekey(
        &mut self,
        volume: &mut impl Volume,
        ssid: &[u8],
        key: &[u8],
    ) -> Result<Summary, EditError> {
        self.edit(volume, ssid, None, Some(key))
    }

    /// The file half of V1 `forget_network`. Strict. The caller disconnects
    /// if the live network is in `gone`.
    pub fn forget_network(
        &mut self,
        volume: &mut impl Volume,
        ssid: &[u8],
    ) -> Result<Forgotten, EditError> {
        let summary = self.change(volume, Mode::Strict, |plan| plan.drop_saved(ssid))?;
        let gone = Gone::of(core::iter::once(ssid));
        Ok(Forgotten { summary, gone })
    }

    /// The file half of V1 `forget_all`. Needs `confirm`, which also allows
    /// replacing a malformed file. Writes even when nothing was saved.
    pub fn forget_all(
        &mut self,
        volume: &mut impl Volume,
        confirm: bool,
    ) -> Result<Forgotten, EditError> {
        if !confirm {
            return Err(EditError::NotConfirmed);
        }
        let mut gone = Gone::NONE;
        let summary = self.change(volume, Mode::Discard, |plan| {
            gone = plan.gone();
            plan.clear();
            Ok(())
        })?;
        Ok(Forgotten { summary, gone })
    }

    /// The file half of V1 `disable`: select no network. Writes only a record
    /// that selects a network or that was read from `wifi.new` alone, which
    /// it promotes. Returns `None` when it wrote nothing: an absent or
    /// malformed file already boots offline and is left as it is, and so is
    /// a `wifi.json` that selects none. `Unreadable` and `Unavailable` mean
    /// the next boot may still join; the caller turns the radio off anyway.
    pub fn disable(&mut self, volume: &mut impl Volume) -> Result<Option<Summary>, EditError> {
        let result = self.disable_inner(volume);
        self.wipe();
        result
    }

    fn disable_inner(&mut self, volume: &mut impl Volume) -> Result<Option<Summary>, EditError> {
        let found = self.store.load_into(volume, &mut self.base);
        match found.summary.state() {
            State::Ok => {}
            State::Absent | State::Malformed => return Ok(None),
            State::Unavailable => return Err(EditError::Unavailable),
            State::Unreadable => return Err(EditError::Unreadable),
        }
        if self.base.selected().is_none() && !found.promote {
            return Ok(None);
        }
        self.commit(volume, found.promote, |plan| {
            plan.selected = None;
            Ok(())
        })
        .map(Some)
    }

    /// The check V1 `join_network(save=True)` makes before it joins. Writes
    /// nothing.
    pub fn check_join(
        &mut self,
        volume: &mut impl Volume,
        ssid: &[u8],
        key: &[u8],
        replace: Option<&[u8]>,
        discard_malformed: bool,
    ) -> Result<(), EditError> {
        check(ssid, key)?;
        let result = self
            .base(volume, join_mode(discard_malformed))
            .and_then(|_| Plan::of(Some(&self.base)).place(ssid, key, replace));
        self.wipe();
        result
    }

    /// The save of V1 `_poll_trial` once the joined network has an address:
    /// place it as `check_join` does and select it, in one commit.
    pub fn save_joined(
        &mut self,
        volume: &mut impl Volume,
        ssid: &[u8],
        key: &[u8],
        replace: Option<&[u8]>,
        discard_malformed: bool,
    ) -> Result<Summary, EditError> {
        check(ssid, key)?;
        self.change(volume, join_mode(discard_malformed), |plan| {
            plan.place(ssid, key, replace)?;
            plan.selected = Some(ssid);
            Ok(())
        })
    }

    /// One mutation: load, let `edit` change the plan, commit. Whatever the
    /// result, the working records are erased when it returns.
    fn change<'a>(
        &mut self,
        volume: &mut impl Volume,
        mode: Mode,
        edit: impl for<'r> FnOnce(&mut Plan<'r, 'a>) -> Result<(), EditError>,
    ) -> Result<Summary, EditError> {
        let result = self
            .base(volume, mode)
            .and_then(|promote| self.commit(volume, promote, edit));
        self.wipe();
        result
    }

    /// V1 `_base` and `_base_strict`: the record a mutation starts from, in
    /// `self.base`. Gives `Loaded::promote`.
    fn base(&mut self, volume: &mut impl Volume, mode: Mode) -> Result<bool, EditError> {
        let Found { summary, promote } = self.store.load_into(volume, &mut self.base);
        match summary.state() {
            State::Ok => Ok(promote),
            State::Absent => Ok(false),
            State::Malformed if mode == Mode::Strict => Err(EditError::Malformed),
            State::Malformed => Ok(false),
            State::Unavailable => Err(EditError::Unavailable),
            State::Unreadable => Err(EditError::Unreadable),
        }
    }

    /// V1 `_commit` of the base as `edit` changes it. Keeps the record and
    /// summary only on success.
    fn commit<'a>(
        &mut self,
        volume: &mut impl Volume,
        promote: bool,
        edit: impl for<'r> FnOnce(&mut Plan<'r, 'a>) -> Result<(), EditError>,
    ) -> Result<Summary, EditError> {
        let mut plan = Plan::of(Some(&self.base));
        edit(&mut plan)?;
        plan.build_on(&mut self.next)?;
        let summary = self
            .store
            .commit(volume, &self.next, promote)
            .map_err(EditError::Commit)?;
        core::mem::swap(&mut self.record, &mut self.next);
        self.summary = Some(summary.clone());
        Ok(summary)
    }
}

const fn join_mode(discard_malformed: bool) -> Mode {
    if discard_malformed {
        Mode::Discard
    } else {
        Mode::Strict
    }
}

impl Default for Profiles {
    fn default() -> Self {
        Self::new()
    }
}

impl fmt::Debug for Profiles {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Profiles")
            .field("record", &self.record)
            .field("state", &self.summary.as_ref().map(Summary::state))
            .finish()
    }
}

#[cfg(test)]
mod tests {
    //! A small in-memory volume with a call log and injected faults. The
    //! power-cut and torn-sector cases of the commit belong to `profile_store`
    //! and are not repeated here. All SSIDs and keys are synthetic. Test names
    //! give the V1 function and, where one exists, the S06 or SET03 fixture
    //! case they follow.

    use super::*;
    use crate::net::profile_codec::{Scratch, decode};
    use crate::net::profile_store::Name;
    use std::boxed::Box;
    use std::collections::VecDeque;
    use std::format;
    use std::string::String;
    use std::sync::{Arc, Mutex};
    use std::vec::Vec;

    const A: (&[u8], &[u8]) = (b"lab-a", b"synthetic-key-a");
    const B: (&[u8], &[u8]) = (b"lab-b", b"synthetic-key-b");
    const C: (&[u8], &[u8]) = (b"lab-c", b"");
    const D: (&[u8], &[u8]) = (b"lab-d", b"synthetic-key-d");
    const E: (&[u8], &[u8]) = (b"lab-e", b"synthetic-key-e");
    const MALFORMED: &[u8] = br#"{"v":2,"networks":[]}"#;

    #[derive(Copy, Clone, Debug, Eq, PartialEq)]
    enum Call {
        Begin,
        End,
        Read(Name),
        Write(Name),
        Rename(Name, Name),
    }

    struct Fake {
        files: [Option<Vec<u8>>; 2],
        state: Option<&'static str>,
        faults: VecDeque<(Call, VfsError)>,
        calls: Vec<Call>,
        /// Yield to other threads inside every call.
        yields: bool,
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
                yields: false,
            }
        }

        fn absent() -> Self {
            Self::mount(None, None)
        }

        fn with(json: &str) -> Self {
            Self::mount(Some(json.as_bytes()), None)
        }

        fn fail(mut self, call: Call, e: VfsError, times: usize) -> Self {
            for _ in 0..times {
                self.faults.push_back((call, e));
            }
            self
        }

        fn fault(&mut self, call: Call) -> Result<(), VfsError> {
            if self.yields {
                std::thread::yield_now();
            }
            if let Some(i) = self.faults.iter().position(|(c, _)| *c == call) {
                return Err(self.faults.remove(i).unwrap().1);
            }
            Ok(())
        }

        fn writes(&self) -> usize {
            self.calls
                .iter()
                .filter(|c| matches!(c, Call::Write(_) | Call::Rename(..)))
                .count()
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
            let data = self.files[slot(name)].as_ref().ok_or(VfsError::NotFound)?;
            let len = data.len().min(buf.len());
            buf[..len].copy_from_slice(&data[..len]);
            Ok(len)
        }

        fn write(&mut self, name: Name, data: &[u8]) -> Result<(), VfsError> {
            self.calls.push(Call::Write(name));
            self.fault(Call::Write(name))?;
            self.files[slot(name)] = Some(data.to_vec());
            Ok(())
        }

        fn rename(&mut self, from: Name, to: Name) -> Result<(), VfsError> {
            self.calls.push(Call::Rename(from, to));
            self.fault(Call::Rename(from, to))?;
            let data = self.files[slot(from)].take().ok_or(VfsError::NotFound)?;
            self.files[slot(to)] = Some(data);
            Ok(())
        }
    }

    fn json(selected: Option<&[u8]>, nets: &[(&[u8], &[u8])]) -> String {
        let s = |b: &[u8]| String::from_utf8(b.to_vec()).unwrap();
        let nets: Vec<String> = nets
            .iter()
            .map(|(n, k)| format!(r#"{{"ssid":"{}","key":"{}"}}"#, s(n), s(k)))
            .collect();
        let sel = selected.map_or("null".into(), |n| format!(r#""{}""#, s(n)));
        format!(
            r#"{{"v":1,"selected":{sel},"networks":[{}]}}"#,
            nets.join(",")
        )
    }

    /// What a second mount reads: (selected, [(ssid, key)]).
    type Saved = (Option<Vec<u8>>, Vec<(Vec<u8>, Vec<u8>)>);

    fn saved(fake: &Fake) -> Saved {
        let data = fake.files[0].as_ref().expect("wifi.json");
        let record = decode(data, &mut Scratch::new()).expect("valid record");
        (
            record.selected().map(|n| n.ssid().as_bytes().to_vec()),
            record
                .networks()
                .map(|n| (n.ssid().as_bytes().to_vec(), n.key().secret().to_vec()))
                .collect(),
        )
    }

    impl Plan<'_, '_> {
        fn build(&self) -> Result<Record, EditError> {
            let mut record = Record::empty();
            self.build_on(&mut record).map(|()| record)
        }
    }

    fn want(selected: Option<(&[u8], &[u8])>, nets: &[(&[u8], &[u8])]) -> Saved {
        (
            selected.map(|n| n.0.to_vec()),
            nets.iter().map(|(n, k)| (n.to_vec(), k.to_vec())).collect(),
        )
    }

    fn profiles() -> Box<Profiles> {
        Box::new(Profiles::new())
    }

    fn names(summary: &Summary) -> Vec<Vec<u8>> {
        summary
            .networks()
            .map(|n| n.ssid().as_bytes().to_vec())
            .collect()
    }

    const MUTATIONS: usize = 13;

    /// Mutation `i`, with arguments that are valid for a record holding A
    /// and B, so only the file's state decides the outcome.
    fn run(i: usize, p: &mut Profiles, v: &mut Fake) -> (&'static str, Result<(), EditError>) {
        match i {
            0 => ("save", p.save(v, D.0, D.1, true).map(drop)),
            1 => ("select", p.select(v, Some(A.0)).map(drop)),
            2 => ("select none", p.select(v, None).map(drop)),
            3 => ("forget", p.forget(v, A.0).map(drop)),
            4 => ("replace", p.replace(v, A.0, D.0, D.1, true).map(drop)),
            5 => ("edit", p.edit(v, A.0, Some(D.0), None).map(drop)),
            6 => ("rekey", p.rekey(v, A.0, D.1).map(drop)),
            7 => ("forget_network", p.forget_network(v, A.0).map(drop)),
            8 => ("forget_all", p.forget_all(v, true).map(drop)),
            9 => ("check_join", p.check_join(v, D.0, D.1, None, false)),
            10 => ("check_join discard", p.check_join(v, D.0, D.1, None, true)),
            11 => (
                "save_joined",
                p.save_joined(v, D.0, D.1, None, false).map(drop),
            ),
            _ => (
                "save_joined discard",
                p.save_joined(v, D.0, D.1, None, true).map(drop),
            ),
        }
    }

    // ---- save (S06 wifi_storage "a save is on flash", "replace the key") ----

    #[test]
    fn save_over_absent_file_selects_and_is_on_flash() {
        let mut v = Fake::absent();
        let mut p = profiles();
        let summary = p.save(&mut v, A.0, A.1, true).unwrap();
        assert_eq!(summary.state(), State::Ok);
        assert!(summary.reason().is_empty());
        assert_eq!(names(&summary), [A.0.to_vec()]);
        assert_eq!(saved(&v), want(Some(A), &[A]));
        assert!(v.files[1].is_none(), "no wifi.new left");
        assert_eq!(p.selected().unwrap().key().secret(), A.1);
        assert_eq!(p.current(&mut v).state(), State::Ok);
    }

    #[test]
    fn save_same_ssid_replaces_key_in_place() {
        let mut v = Fake::with(&json(Some(B.0), &[A, B]));
        let mut p = profiles();
        p.save(&mut v, A.0, b"synthetic-new-key", false).unwrap();
        assert_eq!(saved(&v), want(Some(B), &[(A.0, b"synthetic-new-key"), B]));
    }

    #[test]
    fn save_without_select_keeps_selection() {
        let mut v = Fake::with(&json(Some(A.0), &[A]));
        let mut p = profiles();
        p.save(&mut v, B.0, B.1, false).unwrap();
        assert_eq!(saved(&v), want(Some(A), &[A, B]));
        let mut v = Fake::with(&json(None, &[A]));
        p.save(&mut v, B.0, B.1, false).unwrap();
        assert_eq!(saved(&v), want(None, &[A, B]));
    }

    #[test]
    fn save_fifth_network_is_full_but_rekey_of_fourth_is_not() {
        let file = json(Some(A.0), &[A, B, C, D]);
        let mut v = Fake::with(&file);
        let mut p = profiles();
        assert_eq!(p.save(&mut v, E.0, E.1, true).unwrap_err(), EditError::Full);
        assert_eq!(v.writes(), 0);
        assert_eq!(v.files[0].as_deref(), Some(file.as_bytes()));
        p.save(&mut v, D.0, b"", true).unwrap();
        assert_eq!(saved(&v), want(Some(D), &[A, B, C, (D.0, b"")]));
    }

    #[test]
    fn save_checks_ssid_then_key_before_touching_the_volume() {
        let mut v = Fake::absent();
        v.state = Some("released");
        let mut p = profiles();
        let long = [b'x'; 33];
        assert_eq!(
            p.save(&mut v, &long, b"short", true).unwrap_err(),
            EditError::Invalid(NetworkProblem::SsidLength)
        );
        assert_eq!(
            p.save(&mut v, b"a\nb", b"", true).unwrap_err(),
            EditError::Invalid(NetworkProblem::SsidControl)
        );
        assert_eq!(
            p.save(&mut v, A.0, b"short", true).unwrap_err(),
            EditError::Invalid(NetworkProblem::KeyForm)
        );
        assert_eq!(
            p.save(&mut v, b"", b"", true).unwrap_err(),
            EditError::Invalid(NetworkProblem::SsidLength)
        );
        assert!(v.calls.is_empty());
        assert_eq!(
            p.save(&mut v, A.0, A.1, true).unwrap_err(),
            EditError::Unavailable
        );
    }

    #[test]
    fn key_and_ssid_limits() {
        let mut p = profiles();
        for (ssid, key, ok) in [
            (&[b'x'; 32][..], &b""[..], true),
            (&[b'x'; 33][..], &b""[..], false),
            (A.0, &[b'k'; 7][..], false),
            (A.0, &[b'k'; 8][..], true),
            (A.0, &[b'k'; 63][..], true),
            (A.0, &[b'k'; 64][..], false),
            (A.0, &[b'a'; 64][..], true),
            (A.0, &[b'a'; 65][..], false),
            (A.0, &b"tab\tin-key"[..], false),
            ("é".repeat(16).as_bytes(), &b""[..], true),
            ("é".repeat(17).as_bytes(), &b""[..], false),
        ] {
            let mut v = Fake::absent();
            assert_eq!(p.save(&mut v, ssid, key, true).is_ok(), ok, "{ok}");
        }
    }

    // ---- select and forget (S06 wifi_storage) ----

    #[test]
    fn select_saved_none_and_unknown() {
        let mut v = Fake::with(&json(Some(A.0), &[A, B]));
        let mut p = profiles();
        p.select(&mut v, Some(B.0)).unwrap();
        assert_eq!(saved(&v), want(Some(B), &[A, B]));
        p.select(&mut v, None).unwrap();
        assert_eq!(saved(&v), want(None, &[A, B]));
        let before = v.writes();
        assert_eq!(
            p.select(&mut v, Some(C.0)).unwrap_err(),
            EditError::NotSaved
        );
        assert_eq!(v.writes(), before);
        // V1 does not check the SSID's form: an invalid one is just not saved.
        assert_eq!(
            p.select(&mut v, Some(b"")).unwrap_err(),
            EditError::NotSaved
        );
    }

    #[test]
    fn select_none_over_absent_file_writes_an_empty_record() {
        let mut v = Fake::absent();
        profiles().select(&mut v, None).unwrap();
        assert_eq!(saved(&v), want(None, &[]));
    }

    #[test]
    fn forget_keeps_order_and_drops_selection() {
        let mut v = Fake::with(&json(Some(B.0), &[A, B, C]));
        let mut p = profiles();
        p.forget(&mut v, A.0).unwrap();
        assert_eq!(saved(&v), want(Some(B), &[B, C]));
        p.forget(&mut v, B.0).unwrap();
        assert_eq!(saved(&v), want(None, &[C]));
        assert_eq!(p.forget(&mut v, B.0).unwrap_err(), EditError::NotSaved);
        assert!(p.selected().is_none());
    }

    // ---- ordinary versus strict (S06 "malformed is replaced", SET03) ----

    #[test]
    fn ordinary_edits_replace_a_malformed_file() {
        let mut v = Fake::mount(Some(MALFORMED), None);
        let mut p = profiles();
        p.save(&mut v, A.0, A.1, true).unwrap();
        assert_eq!(saved(&v), want(Some(A), &[A]));

        let mut v = Fake::mount(Some(MALFORMED), None);
        p.select(&mut v, None).unwrap();
        assert_eq!(saved(&v), want(None, &[]));

        // The empty record has nothing to forget or select.
        let mut v = Fake::mount(Some(MALFORMED), None);
        assert_eq!(p.forget(&mut v, A.0).unwrap_err(), EditError::NotSaved);
        assert_eq!(
            p.select(&mut v, Some(A.0)).unwrap_err(),
            EditError::NotSaved
        );
        assert_eq!(v.files[0].as_deref(), Some(MALFORMED));
    }

    #[test]
    fn strict_edits_refuse_a_malformed_file_and_write_nothing() {
        let mut p = profiles();
        for i in 0..MUTATIONS {
            let mut v = Fake::mount(Some(MALFORMED), None);
            let (name, result) = run(i, &mut p, &mut v);
            let strict = !matches!(
                name,
                "save"
                    | "select"
                    | "select none"
                    | "forget"
                    | "forget_all"
                    | "check_join discard"
                    | "save_joined discard"
            );
            if strict {
                assert_eq!(result, Err(EditError::Malformed), "{name}");
                assert_eq!(v.writes(), 0, "{name}");
            } else {
                // Ordinary edits see an empty record: forget and select of A
                // find nothing, the rest write.
                let refused = matches!(name, "forget" | "select");
                assert_eq!(result.is_err(), refused, "{name}");
                assert_eq!(
                    v.writes() == 0,
                    refused || name == "check_join discard",
                    "{name}"
                );
            }
        }
        // Discarding variants wrote; the strict ones did not.
        let mut v = Fake::mount(Some(MALFORMED), None);
        assert_eq!(
            p.replace(&mut v, A.0, B.0, B.1, true).unwrap_err(),
            EditError::Malformed
        );
        assert_eq!(
            p.edit(&mut v, A.0, None, Some(B.1)).unwrap_err(),
            EditError::Malformed
        );
        assert_eq!(
            p.forget_network(&mut v, A.0).unwrap_err(),
            EditError::Malformed
        );
        assert_eq!(v.writes(), 0);
        assert_eq!(v.files[0].as_deref(), Some(MALFORMED));
    }

    #[test]
    fn confirmed_or_discarding_edits_replace_a_malformed_file() {
        let mut p = profiles();
        let mut v = Fake::mount(Some(MALFORMED), None);
        let all = p.forget_all(&mut v, true).unwrap();
        assert!(all.gone.is_empty());
        assert_eq!(saved(&v), want(None, &[]));

        let mut v = Fake::mount(Some(MALFORMED), None);
        p.check_join(&mut v, A.0, A.1, None, true).unwrap();
        assert_eq!(v.writes(), 0);
        p.save_joined(&mut v, A.0, A.1, None, true).unwrap();
        assert_eq!(saved(&v), want(Some(A), &[A]));
    }

    #[test]
    fn absent_file_is_an_empty_record_in_every_mode() {
        let mut p = profiles();
        let mut v = Fake::absent();
        assert_eq!(
            p.edit(&mut v, A.0, None, Some(B.1)).unwrap_err(),
            EditError::NotSaved
        );
        assert_eq!(
            p.replace(&mut v, A.0, B.0, B.1, true).unwrap_err(),
            EditError::NotSaved
        );
        assert_eq!(
            p.forget_network(&mut v, A.0).unwrap_err(),
            EditError::NotSaved
        );
        assert_eq!(v.writes(), 0);
        p.check_join(&mut v, A.0, A.1, None, false).unwrap();
        let all = p.forget_all(&mut v, true).unwrap();
        assert!(all.gone.is_empty());
        assert_eq!(saved(&v), want(None, &[]));
    }

    #[test]
    fn unreadable_or_unavailable_is_never_an_empty_list() {
        let file = json(Some(A.0), &[A, B]);
        for (fake, error) in [
            (
                Fake::with(&file).fail(Call::Read(Name::File), VfsError::Io, 3),
                EditError::Unreadable,
            ),
            (
                Fake::with(&file).fail(Call::Read(Name::File), VfsError::NoMemory, 3),
                EditError::Unreadable,
            ),
            (
                Fake::with(&file).fail(Call::Begin, VfsError::NoDevice, 1),
                EditError::Unavailable,
            ),
            (
                Fake::with(&file).fail(Call::Read(Name::File), VfsError::Stale, 1),
                EditError::Unavailable,
            ),
        ] {
            let faults = fake.faults;
            let mut p = profiles();
            // Each mutation on a fresh volume, so each sees the fault.
            for i in 0..MUTATIONS {
                let mut v = Fake::with(&file);
                v.faults = faults.clone();
                let (name, result) = run(i, &mut p, &mut v);
                assert_eq!(result, Err(error), "{name}");
                assert_eq!(v.files[0].as_deref(), Some(file.as_bytes()), "{name}");
                assert!(v.files[1].is_none(), "{name}");
            }
        }
        let mut v = Fake::with(&file);
        v.state = Some("released");
        let mut p = profiles();
        for i in 0..MUTATIONS {
            let (name, result) = run(i, &mut p, &mut v);
            assert_eq!(result, Err(EditError::Unavailable), "{name}");
        }
        assert!(v.calls.is_empty());
        assert_eq!(EditError::Unavailable.errno(), Some(19));
        assert_eq!(EditError::Unreadable.errno(), Some(5));
    }

    #[test]
    fn two_failed_reads_then_success_edits() {
        let mut v = Fake::with(&json(None, &[A])).fail(Call::Read(Name::File), VfsError::Io, 2);
        profiles().select(&mut v, Some(A.0)).unwrap();
        assert_eq!(saved(&v), want(Some(A), &[A]));
    }

    // ---- replace (SET03 wifi page "replace") ----

    #[test]
    fn replace_takes_the_place_and_selects() {
        let mut v = Fake::with(&json(Some(A.0), &[A, B, C]));
        let mut p = profiles();
        p.replace(&mut v, B.0, D.0, D.1, true).unwrap();
        assert_eq!(saved(&v), want(Some(D), &[A, D, C]));
    }

    #[test]
    fn replace_selected_without_select_selects_none() {
        let mut v = Fake::with(&json(Some(B.0), &[A, B]));
        let mut p = profiles();
        p.replace(&mut v, B.0, D.0, D.1, false).unwrap();
        assert_eq!(saved(&v), want(None, &[A, D]));
        // Another network's selection stays.
        let mut v = Fake::with(&json(Some(A.0), &[A, B]));
        p.replace(&mut v, B.0, D.0, D.1, false).unwrap();
        assert_eq!(saved(&v), want(Some(A), &[A, D]));
    }

    #[test]
    fn replace_same_ssid_changes_the_key_only() {
        let mut v = Fake::with(&json(Some(B.0), &[A, B]));
        let mut p = profiles();
        p.replace(&mut v, A.0, A.0, b"", false).unwrap();
        assert_eq!(saved(&v), want(Some(B), &[(A.0, b""), B]));
        p.replace(&mut v, A.0, A.0, A.1, true).unwrap();
        assert_eq!(saved(&v), want(Some(A), &[A, B]));
    }

    #[test]
    fn replace_errors_in_v1_order() {
        let mut v = Fake::with(&json(Some(A.0), &[A, B]));
        let mut p = profiles();
        // Arguments before the load, even on a malformed file.
        let mut m = Fake::mount(Some(MALFORMED), None);
        assert_eq!(
            p.replace(&mut m, A.0, b"", b"", true).unwrap_err(),
            EditError::Invalid(NetworkProblem::SsidLength)
        );
        assert_eq!(
            p.replace(&mut m, A.0, D.0, b"short", true).unwrap_err(),
            EditError::Invalid(NetworkProblem::KeyForm)
        );
        assert!(m.calls.is_empty());
        // `old` is looked up before the new SSID is.
        assert_eq!(
            p.replace(&mut v, C.0, B.0, B.1, true).unwrap_err(),
            EditError::NotSaved
        );
        assert_eq!(
            p.replace(&mut v, A.0, B.0, B.1, true).unwrap_err(),
            EditError::AlreadySaved
        );
        assert_eq!(v.writes(), 0);
    }

    #[test]
    fn replace_works_with_four_saved() {
        let mut v = Fake::with(&json(None, &[A, B, C, D]));
        profiles().replace(&mut v, D.0, E.0, E.1, true).unwrap();
        assert_eq!(saved(&v), want(Some(E), &[A, B, C, E]));
    }

    // ---- edit and rekey (SET03) ----

    #[test]
    fn edit_rename_follows_selection_and_keeps_key() {
        let mut v = Fake::with(&json(Some(A.0), &[A, B]));
        let mut p = profiles();
        p.edit(&mut v, A.0, Some(D.0), None).unwrap();
        assert_eq!(saved(&v), want(Some((D.0, A.1)), &[(D.0, A.1), B]));
        p.edit(&mut v, B.0, Some(E.0), Some(E.1)).unwrap();
        assert_eq!(saved(&v), want(Some((D.0, A.1)), &[(D.0, A.1), E]));
        // A rename to the same name is allowed.
        p.edit(&mut v, E.0, Some(E.0), None).unwrap();
        assert_eq!(saved(&v), want(Some((D.0, A.1)), &[(D.0, A.1), E]));
    }

    #[test]
    fn rekey_keeps_name_place_and_selection() {
        let mut v = Fake::with(&json(Some(B.0), &[A, B, C]));
        let mut p = profiles();
        p.rekey(&mut v, B.0, b"").unwrap();
        assert_eq!(saved(&v), want(Some((B.0, b"")), &[A, (B.0, b""), C]));
        assert!(p.selected().unwrap().key().is_open());
        assert_eq!(
            p.rekey(&mut v, B.0, b"short").unwrap_err(),
            EditError::Invalid(NetworkProblem::KeyForm)
        );
        assert_eq!(p.rekey(&mut v, D.0, D.1).unwrap_err(), EditError::NotSaved);
    }

    #[test]
    fn edit_errors_in_v1_order() {
        let mut p = profiles();
        let mut off = Fake::absent();
        off.state = Some("released");
        assert_eq!(
            p.edit(&mut off, b"", None, None).unwrap_err(),
            EditError::NothingToChange
        );
        assert_eq!(
            p.edit(&mut off, A.0, Some(b""), Some(b"short"))
                .unwrap_err(),
            EditError::Invalid(NetworkProblem::SsidLength)
        );
        assert_eq!(
            p.edit(&mut off, A.0, Some(D.0), Some(b"short"))
                .unwrap_err(),
            EditError::Invalid(NetworkProblem::KeyForm)
        );
        assert!(off.calls.is_empty());
        assert_eq!(
            p.edit(&mut off, A.0, Some(D.0), None).unwrap_err(),
            EditError::Unavailable
        );
        let mut v = Fake::with(&json(None, &[A, B]));
        assert_eq!(
            p.edit(&mut v, C.0, Some(A.0), None).unwrap_err(),
            EditError::NotSaved
        );
        assert_eq!(
            p.edit(&mut v, A.0, Some(B.0), None).unwrap_err(),
            EditError::AlreadySaved
        );
        assert_eq!(v.writes(), 0);
    }

    // ---- forget_network and forget_all (SET03) ----

    #[test]
    fn forget_network_reports_the_removed_name() {
        let mut v = Fake::with(&json(Some(A.0), &[A, B]));
        let mut p = profiles();
        let f = p.forget_network(&mut v, A.0).unwrap();
        assert!(f.gone.contains(A.0) && !f.gone.contains(B.0));
        assert_eq!(f.gone.len(), 1);
        assert_eq!(saved(&v), want(None, &[B]));
        assert_eq!(
            p.forget_network(&mut v, A.0).unwrap_err(),
            EditError::NotSaved
        );
    }

    #[test]
    fn forget_all_needs_confirm_first_and_reports_every_name() {
        let mut p = profiles();
        let mut off = Fake::absent();
        off.state = Some("released");
        assert_eq!(
            p.forget_all(&mut off, false).unwrap_err(),
            EditError::NotConfirmed
        );
        assert!(off.calls.is_empty());
        let mut v = Fake::with(&json(Some(C.0), &[A, B, C]));
        let f = p.forget_all(&mut v, true).unwrap();
        assert_eq!(f.gone.len(), 3);
        assert!(f.gone.contains(A.0) && f.gone.contains(B.0) && f.gone.contains(C.0));
        assert!(!f.gone.contains(D.0));
        assert_eq!(saved(&v), want(None, &[]));
        assert!(p.selected().is_none());
    }

    // ---- join_network plan check and post-address save (SET03 trial) ----

    #[test]
    fn check_join_errors_and_writes_nothing() {
        let mut p = profiles();
        let mut v = Fake::with(&json(Some(A.0), &[A, B, C, D]));
        assert_eq!(
            p.check_join(&mut v, E.0, E.1, None, false).unwrap_err(),
            EditError::FullNameOne
        );
        assert_eq!(EditError::FullNameOne.kind(), "FullError");
        assert_eq!(
            p.check_join(&mut v, E.0, E.1, Some(b"lab-x"), false)
                .unwrap_err(),
            EditError::ReplaceNotSaved
        );
        // A saved SSID ignores `replace`, even one that is not saved.
        p.check_join(&mut v, A.0, b"", Some(b"lab-x"), false)
            .unwrap();
        p.check_join(&mut v, E.0, E.1, Some(B.0), false).unwrap();
        assert_eq!(v.writes(), 0);
        assert_eq!(
            p.check_join(&mut v, b"", b"", None, false).unwrap_err(),
            EditError::Invalid(NetworkProblem::SsidLength)
        );
    }

    #[test]
    fn save_joined_places_and_selects() {
        let mut p = profiles();
        let mut v = Fake::with(&json(Some(B.0), &[A, B, C, D]));
        p.save_joined(&mut v, E.0, E.1, Some(B.0), false).unwrap();
        assert_eq!(saved(&v), want(Some(E), &[A, E, C, D]));
        p.save_joined(&mut v, A.0, b"", None, false).unwrap();
        assert_eq!(saved(&v), want(Some((A.0, b"")), &[(A.0, b""), E, C, D]));
    }

    // ---- disable (SET03 wifi_trial "disable") ----

    #[test]
    fn disable_clears_the_selection_and_keeps_the_networks() {
        let mut p = profiles();
        let mut v = Fake::with(&json(Some(B.0), &[A, B]));
        let summary = p.disable(&mut v).unwrap().expect("written");
        assert!(summary.selected().is_none());
        assert_eq!(saved(&v), want(None, &[A, B]));
        assert!(p.selected().is_none());
    }

    #[test]
    fn disable_leaves_absent_malformed_and_unselected_files_alone() {
        let unselected = json(None, &[A]);
        for file in [None, Some(MALFORMED), Some(unselected.as_bytes())] {
            let mut p = profiles();
            let mut v = Fake::mount(file, None);
            assert!(p.disable(&mut v).unwrap().is_none());
            assert_eq!(v.writes(), 0);
            assert_eq!(v.files[0].as_deref(), file);
        }
    }

    #[test]
    fn disable_promotes_a_temporary_only_record_even_without_selection() {
        for selected in [None, Some(A.0)] {
            let temp = json(selected, &[A, B]);
            let mut p = profiles();
            let mut v = Fake::mount(None, Some(temp.as_bytes()));
            p.disable(&mut v).unwrap().expect("written");
            assert_eq!(
                v.calls
                    .iter()
                    .filter(|c| matches!(c, Call::Rename(..)))
                    .count(),
                2
            );
            assert_eq!(saved(&v), want(None, &[A, B]));
            assert!(v.files[1].is_none());
        }
    }

    #[test]
    fn disable_reports_why_it_could_not_write() {
        let mut p = profiles();
        let mut v = Fake::with(&json(Some(A.0), &[A]));
        v.state = Some("released");
        assert_eq!(p.disable(&mut v).unwrap_err(), EditError::Unavailable);
        let mut v =
            Fake::with(&json(Some(A.0), &[A])).fail(Call::Read(Name::File), VfsError::Io, 3);
        let e = p.disable(&mut v).unwrap_err();
        assert_eq!(e, EditError::Unreadable);
        assert_eq!(format!("{e}"), "saved settings unreadable");
        assert_eq!(v.writes(), 0);
        let mut v =
            Fake::with(&json(Some(A.0), &[A])).fail(Call::Write(Name::Temp), VfsError::Io, 1);
        assert_eq!(
            p.disable(&mut v).unwrap_err(),
            EditError::Commit(CommitError::Vfs(VfsError::Io))
        );
        assert_eq!(saved(&v), want(Some(A), &[A]));
    }

    // ---- temporary-only records under strict and confirmed edits ----

    /// A strict edit of a record that only `wifi.new` holds promotes it like
    /// an ordinary one: the temporary record is not malformed.
    #[test]
    fn strict_edits_promote_a_temporary_only_record() {
        for i in [4, 5, 6, 7, 11] {
            let temp = json(Some(A.0), &[A, B]);
            let mut p = profiles();
            let mut v = Fake::mount(None, Some(temp.as_bytes()));
            let (name, result) = run(i, &mut p, &mut v);
            result.unwrap_or_else(|e| panic!("{name}: {e:?}"));
            let first = v
                .calls
                .iter()
                .find(|c| matches!(c, Call::Write(_) | Call::Rename(..)))
                .copied();
            assert_eq!(first, Some(Call::Rename(Name::Temp, Name::File)), "{name}");
            assert!(v.files[1].is_none(), "{name}");
            assert!(v.files[0].is_some(), "{name}");
        }
        // check_join reads the temporary record and writes nothing.
        let temp = json(Some(A.0), &[A, B, C, D]);
        let mut p = profiles();
        let mut v = Fake::mount(None, Some(temp.as_bytes()));
        assert_eq!(
            p.check_join(&mut v, E.0, E.1, None, false),
            Err(EditError::FullNameOne)
        );
        assert_eq!(p.check_join(&mut v, E.0, E.1, Some(B.0), false), Ok(()));
        assert_eq!(v.writes(), 0);
    }

    #[test]
    fn forget_all_promotes_a_temporary_only_record() {
        let temp = json(Some(A.0), &[A, B]);
        let mut p = profiles();
        let mut v = Fake::mount(None, Some(temp.as_bytes()));
        let forgotten = p.forget_all(&mut v, true).unwrap();
        assert_eq!(forgotten.gone.len(), 2);
        assert!(forgotten.gone.contains(A.0) && forgotten.gone.contains(B.0));
        assert_eq!(
            v.calls
                .iter()
                .filter(|c| matches!(c, Call::Rename(..)))
                .count(),
            2
        );
        assert_eq!(saved(&v), want(None, &[]));
        assert!(v.files[1].is_none());
    }

    // ---- promotion and commit failures (S06 "interrupted save") ----

    #[test]
    fn temporary_only_record_is_promoted_before_rewrite() {
        let temp = json(Some(A.0), &[A]);
        let mut v = Fake::mount(None, Some(temp.as_bytes()));
        let mut p = profiles();
        p.save(&mut v, B.0, B.1, false).unwrap();
        let first_write = v
            .calls
            .iter()
            .position(|c| matches!(c, Call::Write(_) | Call::Rename(..)))
            .unwrap();
        assert_eq!(v.calls[first_write], Call::Rename(Name::Temp, Name::File));
        assert_eq!(v.calls[first_write + 1], Call::Write(Name::Temp));
        assert_eq!(saved(&v), want(Some(A), &[A, B]));
        assert!(v.files[1].is_none());
        // The next change loads wifi.json and does not promote.
        v.calls.clear();
        p.select(&mut v, Some(B.0)).unwrap();
        assert!(!v.calls.contains(&Call::Read(Name::Temp)));
        assert_eq!(
            v.calls
                .iter()
                .filter(|c| matches!(c, Call::Rename(..)))
                .count(),
            1
        );
    }

    #[test]
    fn failed_promotion_keeps_the_temporary_record() {
        let temp = json(Some(A.0), &[A]);
        let mut v = Fake::mount(None, Some(temp.as_bytes())).fail(
            Call::Rename(Name::Temp, Name::File),
            VfsError::Io,
            1,
        );
        let mut p = profiles();
        let e = p.save(&mut v, B.0, B.1, true).unwrap_err();
        assert_eq!(e, EditError::Commit(CommitError::Vfs(VfsError::Io)));
        assert_eq!((e.kind(), e.errno()), ("OSError", Some(5)));
        assert_eq!(v.files[1].as_deref(), Some(temp.as_bytes()));
        assert!(v.files[0].is_none());
    }

    #[test]
    fn failed_commit_keeps_last_record_and_summary() {
        let mut v = Fake::with(&json(Some(A.0), &[A]));
        let mut p = profiles();
        p.load(&mut v);
        let mut v = v.fail(Call::Write(Name::Temp), VfsError::NoMemory, 1);
        let e = p.save(&mut v, B.0, B.1, true).unwrap_err();
        assert_eq!((e.kind(), e.errno()), ("MemoryError", None));
        assert_eq!(p.selected().unwrap().ssid().as_bytes(), A.0);
        assert_eq!(names(&p.current(&mut v)), [A.0.to_vec()]);
        assert_eq!(saved(&v), want(Some(A), &[A]));
        let mut v = v.fail(Call::Write(Name::Temp), VfsError::Stale, 1);
        assert_eq!(
            p.save(&mut v, B.0, B.1, true).unwrap_err(),
            EditError::Commit(CommitError::Unavailable)
        );
    }

    #[test]
    fn rejected_edit_keeps_last_record() {
        let mut v = Fake::with(&json(Some(A.0), &[A]));
        let mut p = profiles();
        p.load(&mut v);
        v.files[0] = Some(json(Some(B.0), &[B]).into_bytes());
        assert_eq!(p.forget(&mut v, A.0).unwrap_err(), EditError::NotSaved);
        // V1 keeps `_s` from the last load or commit, not from the base.
        assert_eq!(p.selected().unwrap().ssid().as_bytes(), A.0);
    }

    // ---- the live link ----

    #[test]
    fn save_during_live_traffic_does_not_join() {
        // The live association was configured from the record at boot.
        let mut v = Fake::with(&json(Some(A.0), &[A]));
        let mut p = profiles();
        p.load(&mut v);
        let live = p.selected().unwrap().ssid().as_bytes().to_vec();
        v.calls.clear();
        // A save and select of another network changes only the file and
        // the record that the next reconnect reads. There is no radio in
        // the interface; the volume sees one load and one commit.
        p.save(&mut v, B.0, B.1, true).unwrap();
        assert_eq!(p.selected().unwrap().ssid().as_bytes(), B.0);
        assert_eq!(live, A.0);
        assert_eq!(
            v.calls.iter().filter(|c| **c == Call::Begin).count(),
            2,
            "one load, one commit"
        );
        // Editing the live network's key or name does not report it gone.
        p.rekey(&mut v, A.0, b"").unwrap();
        p.edit(&mut v, A.0, Some(D.0), None).unwrap();
        // Forgetting another network leaves the live one connected.
        let f = p.forget_network(&mut v, B.0).unwrap();
        assert!(!f.gone.contains(&live));
        // Forgetting the renamed one does not match the old live name either:
        // V1 compares the service's network with the names removed.
        let f = p.forget_network(&mut v, D.0).unwrap();
        assert!(!f.gone.contains(&live) && f.gone.contains(D.0));
    }

    // ---- serialization ----

    #[test]
    fn concurrent_mutations_are_serialized() {
        // Four writers start from a record that only wifi.new holds. If a
        // load and its commit could interleave with another commit, a later
        // writer would promote a missing wifi.new or lose a network.
        for _ in 0..20 {
            let temp = json(None, &[A]);
            let mut fake = Fake::mount(None, Some(temp.as_bytes()));
            fake.yields = true;
            let shared = Arc::new(Mutex::new((profiles(), fake)));
            let threads: Vec<_> = [B, C, D]
                .into_iter()
                .map(|net| {
                    let shared = Arc::clone(&shared);
                    std::thread::spawn(move || {
                        let mut guard = shared.lock().unwrap();
                        let (p, v) = &mut *guard;
                        p.save(v, net.0, net.1, true).unwrap();
                    })
                })
                .collect();
            for t in threads {
                t.join().unwrap();
            }
            let guard = shared.lock().unwrap();
            let (sel, nets) = saved(&guard.1);
            assert_eq!(nets.len(), 4);
            assert_eq!(nets[0].0, A.0);
            assert!(sel.is_some());
            let promotions = guard
                .1
                .calls
                .iter()
                .filter(|c| **c == Call::Rename(Name::Temp, Name::File))
                .count();
            assert_eq!(promotions, 4, "one promotion and three commits");
        }
    }

    #[test]
    fn split_load_and_commit_would_lose_a_network() {
        // What the exclusive borrow prevents, shown with the store directly:
        // two loads, then two commits. The second commit drops the first
        // writer's network and fails its stale promotion.
        let temp = json(None, &[A]);
        let mut v = Fake::mount(None, Some(temp.as_bytes()));
        let mut store = Box::new(Store::new());
        let first = store.load(&mut v);
        let second = store.load(&mut v);
        assert!(first.promote && second.promote);
        let mut plan = Plan::of(first.record.as_ref());
        plan.push(B.0, B.1);
        store
            .commit(&mut v, &plan.build().unwrap(), first.promote)
            .unwrap();
        let mut plan = Plan::of(second.record.as_ref());
        plan.push(C.0, C.1);
        assert_eq!(
            store
                .commit(&mut v, &plan.build().unwrap(), second.promote)
                .map(drop),
            Err(CommitError::Vfs(VfsError::NotFound))
        );
        assert_eq!(saved(&v), want(None, &[A, B]));
    }

    // ---- the working records ----

    /// After each mutation, and after each way it can fail, no name and no
    /// key is left in the working records. A failed one keeps the last record.
    #[test]
    fn no_mutation_leaves_a_working_record() {
        let file = json(Some(A.0), &[A, B]);
        let faults = [
            None,
            Some((Call::Begin, 1)),
            Some((Call::Read(Name::File), 3)),
            Some((Call::Write(Name::Temp), 1)),
            Some((Call::Rename(Name::Temp, Name::File), 1)),
        ];
        let files = [Some(file.as_bytes()), None, Some(MALFORMED)];
        for (i, fault, data) in (0..MUTATIONS)
            .flat_map(|i| faults.iter().map(move |f| (i, f)))
            .flat_map(|(i, f)| files.iter().map(move |d| (i, f, d)))
        {
            let mut p = profiles();
            p.load(&mut Fake::with(&json(Some(E.0), &[E])));
            let mut v = Fake::mount(*data, None);
            if let Some((call, times)) = *fault {
                v = v.fail(call, VfsError::Io, times);
            }
            let (name, result) = run(i, &mut p, &mut v);
            for record in [&p.base, &p.next] {
                assert_eq!(record.networks().count(), 0, "{name} {fault:?}");
                assert!(record.selected().is_none(), "{name} {fault:?}");
            }
            if result.is_err() {
                assert_eq!(p.selected().unwrap().key().secret(), E.1, "{name}");
            }
        }
    }

    #[test]
    fn disable_leaves_no_working_record() {
        for (file, writes) in [(json(Some(A.0), &[A]), true), (json(None, &[A]), false)] {
            let mut v = Fake::with(&file);
            let mut p = profiles();
            assert_eq!(p.disable(&mut v).unwrap().is_some(), writes);
            assert_eq!(p.base.networks().count() + p.next.networks().count(), 0);
        }
    }

    #[test]
    fn reset_forgets_the_last_load() {
        let mut v = Fake::with(&json(Some(A.0), &[A]));
        let mut p = profiles();
        p.load(&mut v);
        assert!(p.selected().is_some());
        p.reset();
        assert!(p.selected().is_none() && p.summary.is_none());
        assert_eq!(p.record.networks().count(), 0);
        // The next `current` reads the file again.
        assert_eq!(names(&p.current(&mut v)), [A.0.to_vec()]);
    }

    // ---- redaction ----

    #[test]
    fn debug_and_messages_carry_no_ssid_or_key() {
        let mut v = Fake::with(&json(Some(A.0), &[A, B]));
        let mut p = profiles();
        p.load(&mut v);
        let f = p.forget_all(&mut v, true).unwrap();
        let mut text = format!("{p:?} {f:?}");
        for e in [
            EditError::Invalid(NetworkProblem::KeyForm),
            EditError::NothingToChange,
            EditError::NotConfirmed,
            EditError::NotSaved,
            EditError::AlreadySaved,
            EditError::Full,
            EditError::FullNameOne,
            EditError::ReplaceNotSaved,
            EditError::Malformed,
            EditError::Unavailable,
            EditError::Unreadable,
            EditError::Commit(CommitError::Mismatch),
            EditError::Commit(CommitError::Vfs(VfsError::Busy)),
        ] {
            text += &format!("{e} {e:?}");
        }
        for secret in [A.0, A.1, B.0, B.1] {
            assert!(
                !text.contains(core::str::from_utf8(secret).unwrap()),
                "{text}"
            );
        }
        assert_eq!(
            format!("{}", EditError::Full),
            "4 networks saved; forget one first"
        );
    }
}
