// SPDX-License-Identifier: Apache-2.0
//! Saved Wi-Fi profiles: the record behind `/system/wifi.json`, its rules and
//! its redacted summary. A file means here what it means to V1's
//! `zeniba_wifi.py`. Static addresses and hotspot settings are not saved, so
//! the record has no place for them.
//!
//! `Builder` is the only way to a `Record` with networks. Every rule is checked
//! on the way, and the types have no way to change a finished record.
//!
//! The JSON codec (N17) and this module share V1's rules as follows.
//!
//! The codec decides, and reports through `Builder::refuse` or
//! `Builder::refuse_network`:
//!
//! - the size, and whether the bytes are one JSON object;
//! - whether every string is one MicroPython can hold: after its escapes are
//!   resolved, each lead byte is followed by its number of continuation bytes
//!   (see `chars`). If one is not, V1's `json.loads` raises, so the reason is
//!   `Malformed::NotJson`. This covers the whole of every string in the file:
//!   field names, unknown fields, values that a later field replaces, and
//!   strings too long for their field;
//! - unknown fields, at the top level and in a network;
//! - whether `networks` is a list and each entry an object. A missing
//!   `networks` is an empty list, a null one is not a list;
//! - which value counts when a field name repeats: the last one. The codec
//!   passes only that value on;
//! - which values of `v` are the number 1. V1 also takes `1.0` and `true`.
//!
//! This module decides everything else: the version, the number of networks,
//! missing, null or wrongly typed `ssid`, `key` and `selected` values (see
//! `Value`), the form of SSIDs and keys, repeated SSIDs, and a selection that
//! names no network.
//!
//! When a file breaks several rules, the reason is the one V1 reports, whatever
//! order the codec found them in.
//!
//! No `Debug` output contains an SSID or a key, and no `Display` output either.

use core::borrow::BorrowMut;
use core::fmt;
use core::hint::black_box;

/// The only record version.
pub const VERSION: u32 = 1;
/// Largest file, in bytes.
pub const MAX_BYTES: usize = 2048;
/// Most networks in a record.
pub const MAX_NETWORKS: usize = 4;
/// Longest SSID, in bytes.
pub const SSID_MAX: usize = 32;
/// Shortest and longest WPA2 passphrase, in characters.
pub const PASSPHRASE_MIN: usize = 8;
pub const PASSPHRASE_MAX: usize = 63;
/// Length of a raw PSK, in hex digits.
pub const PSK_DIGITS: usize = 64;
/// Read attempts before a file counts as unreadable.
pub const READ_ATTEMPTS: u32 = 3;

/// What is wrong with one network. The order is the order of V1's checks.
#[derive(Copy, Clone, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub enum NetworkProblem {
    /// The entry is not a JSON object. Reported by the codec.
    NotObject,
    /// The entry has a field other than `ssid` and `key`. Reported by the codec.
    UnknownField,
    /// The SSID is missing, null or another JSON type. For a string whose bytes
    /// MicroPython refuses, the codec reports `Malformed::NotJson` instead.
    /// `Ssid::new` gives this problem for such bytes only as a fallback.
    SsidNotString,
    /// The SSID is not 1 to 32 bytes long.
    SsidLength,
    /// The SSID contains a control character.
    SsidControl,
    /// The key is null or another JSON type.
    KeyNotString,
    /// The key is neither empty, a passphrase nor a raw PSK. `Key::new` also
    /// gives this for bytes that MicroPython refuses, as a fallback like the one
    /// of `SsidNotString`.
    KeyForm,
    /// The SSID is the one of an earlier network.
    Repeated,
}

impl fmt::Display for NetworkProblem {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::NotObject => "not an object",
            Self::UnknownField => "unknown field (allowed: ssid, key)",
            Self::SsidNotString => "ssid is not a string",
            Self::SsidLength => "ssid is not 1 to 32 bytes",
            Self::SsidControl => "ssid contains a control character",
            Self::KeyNotString => "key is not a string",
            Self::KeyForm => {
                "key is not empty, 8 to 63 printable ASCII characters or 64 hex digits"
            }
            Self::Repeated => "ssid repeats an earlier network",
        })
    }
}

/// Why a file is malformed. The order is the order of V1's checks, so the least
/// of several reasons is the one to report.
#[derive(Copy, Clone, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub enum Malformed {
    /// More than `MAX_BYTES`. Reported by the codec.
    TooLarge,
    /// Not JSON, or a string somewhere in the file has bytes that are not a
    /// MicroPython string. Reported by the codec.
    NotJson,
    /// Reported by the codec.
    NotObject,
    /// A top-level field other than `v`, `selected` and `networks`. Reported by
    /// the codec.
    UnknownField,
    /// `v` is missing or not 1.
    Version,
    /// Reported by the codec.
    NetworksNotList,
    TooManyNetworks,
    Network {
        /// Place in the list, from 1.
        position: u8,
        problem: NetworkProblem,
    },
    /// `selected` is neither null nor the SSID of a network in the record.
    Selection,
}

impl fmt::Display for Malformed {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::TooLarge => return write!(f, "larger than {MAX_BYTES} bytes"),
            Self::NotJson => "not JSON",
            Self::NotObject => "not a JSON object",
            Self::UnknownField => "unknown top-level field (allowed: v, selected, networks)",
            Self::Version => return write!(f, "v is not {VERSION}"),
            Self::NetworksNotList => "networks is not a list",
            Self::TooManyNetworks => return write!(f, "more than {MAX_NETWORKS} networks"),
            Self::Network { position, problem } => {
                return write!(f, "network {position}: {problem}");
            }
            Self::Selection => "selected does not name a saved network",
        })
    }
}

/// At most `N` bytes in place, erased when dropped. Unused bytes are zero.
#[derive(Clone, Eq, PartialEq)]
struct Text<const N: usize> {
    bytes: [u8; N],
    len: u8,
}

impl<const N: usize> Text<N> {
    const EMPTY: Self = Self {
        bytes: [0; N],
        len: 0,
    };

    /// `bytes` in place of the old text. False, and no change, if they do not
    /// fit.
    fn set(&mut self, bytes: &[u8]) -> bool {
        let (Ok(len), true) = (u8::try_from(bytes.len()), bytes.len() <= N) else {
            return false;
        };
        let (text, rest) = self.bytes.split_at_mut(bytes.len());
        text.copy_from_slice(bytes);
        rest.fill(0);
        self.len = len;
        true
    }

    /// `None` if `bytes` does not fit.
    fn new(bytes: &[u8]) -> Option<Self> {
        const { assert!(N <= u8::MAX as usize) };
        let mut text = Self {
            bytes: [0; N],
            len: u8::try_from(bytes.len()).ok()?,
        };
        text.bytes.get_mut(..bytes.len())?.copy_from_slice(bytes);
        Some(text)
    }

    fn as_bytes(&self) -> &[u8] {
        self.bytes.get(..usize::from(self.len)).unwrap_or(&[])
    }

    /// Zero the bytes. Safe Rust cannot guarantee this: only a volatile write
    /// must be kept by the compiler, and that is unsafe. `black_box` makes the
    /// present compiler keep the writes, but is documented as best effort.
    ///
    /// Moving a value also leaves its old bytes behind, and no `Drop` runs for
    /// them. N20 owns the place where records live. It has to keep the moves
    /// few and clear that memory with volatile writes if it needs a guarantee.
    fn erase(&mut self) {
        self.bytes.fill(0);
        self.len = 0;
        black_box(&*self);
    }
}

impl<const N: usize> Drop for Text<N> {
    fn drop(&mut self) {
        self.erase();
    }
}

/// The characters of `bytes` as V1 sees them, given to `each` by value as `ord`
/// gives it. Returns their number, or `None` if `bytes` cannot be a string in
/// V1.
///
/// MicroPython checks only that every lead byte is followed by its number of
/// continuation bytes. A lone surrogate from a `\u` escape is therefore a valid
/// string, and `str` would be too strict here. An overlong form has the value
/// it encodes, so it neither hides a control character nor counts as more than
/// one character.
///
/// The codec refuses the whole file for a string that gives `None` here, so in
/// this module `None` is only a fallback for other callers.
pub(super) fn chars(bytes: &[u8], mut each: impl FnMut(u32)) -> Option<usize> {
    let mut count = 0;
    let mut rest = bytes.iter();
    while let Some(&lead) = rest.next() {
        let (mut value, more) = match lead {
            0x00..=0x7f => (u32::from(lead), 0),
            0xc0..=0xdf => (u32::from(lead & 0x1f), 1),
            0xe0..=0xef => (u32::from(lead & 0x0f), 2),
            0xf0..=0xf7 => (u32::from(lead & 0x07), 3),
            _ => return None,
        };
        for _ in 0..more {
            match rest.next() {
                Some(&byte @ 0x80..=0xbf) => value = value << 6 | u32::from(byte & 0x3f),
                _ => return None,
            }
        }
        each(value);
        count += 1;
    }
    Some(count)
}

/// A valid network name.
#[derive(Clone, Eq, PartialEq)]
pub struct Ssid(Text<SSID_MAX>);

impl Ssid {
    /// No name yet. Only for a place that `set` fills.
    pub(super) const BLANK: Self = Self(Text::EMPTY);

    /// Puts a name that passed `check` in place.
    pub(super) fn set(&mut self, ssid: &[u8]) {
        self.0.set(ssid);
    }

    /// `ssid` is the text as MicroPython stores it. The length is checked
    /// first, so the start of an overlong SSID gives the same problem as all of
    /// it, if that start is itself longer than 32 bytes.
    pub fn new(ssid: &[u8]) -> Result<Self, NetworkProblem> {
        Self::check(ssid)?;
        Text::new(ssid).map(Self).ok_or(NetworkProblem::SsidLength)
    }

    /// The rules of `new`, without a copy of the name.
    pub fn check(ssid: &[u8]) -> Result<(), NetworkProblem> {
        if ssid.is_empty() || ssid.len() > SSID_MAX {
            return Err(NetworkProblem::SsidLength);
        }
        let mut control = false;
        chars(ssid, |value| control |= value < 0x20 || value == 0x7f)
            .ok_or(NetworkProblem::SsidNotString)?;
        if control {
            return Err(NetworkProblem::SsidControl);
        }
        Ok(())
    }

    /// The name. Not for logs.
    pub fn as_bytes(&self) -> &[u8] {
        self.0.as_bytes()
    }
}

impl fmt::Debug for Ssid {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Ssid(..)")
    }
}

/// Longest valid key in bytes: a passphrase whose characters all have the
/// four-byte overlong form that V1 accepts.
const KEY_BYTES: usize = PASSPHRASE_MAX * 4;

/// A valid key: empty for an open network, a passphrase of 8 to 63 printable
/// ASCII characters, or a raw PSK of 64 hex digits. It cannot be cloned.
pub struct Key(Text<KEY_BYTES>);

impl Key {
    /// An open network's key, or the place that `set` fills.
    pub(super) const BLANK: Self = Self(Text::EMPTY);

    /// Puts a key that passed `check` in place.
    pub(super) fn set(&mut self, key: &[u8]) {
        self.0.set(key);
    }

    /// `key` is the text as MicroPython stores it. Characters are counted as V1
    /// counts them, so a passphrase may hold overlong forms of printable ASCII.
    /// They are kept as they are.
    pub fn new(key: &[u8]) -> Result<Self, NetworkProblem> {
        Self::check(key)?;
        Text::new(key).map(Self).ok_or(NetworkProblem::KeyForm)
    }

    /// The rules of `new`, without a copy of the key.
    pub fn check(key: &[u8]) -> Result<(), NetworkProblem> {
        let mut printable = true;
        let count = chars(key, |value| printable &= (0x20..=0x7e).contains(&value));
        let valid = match count {
            Some(0) => true,
            Some(PASSPHRASE_MIN..=PASSPHRASE_MAX) => printable,
            // 64 characters of one byte each.
            Some(PSK_DIGITS) => key.iter().all(u8::is_ascii_hexdigit),
            _ => false,
        };
        if !valid || key.len() > KEY_BYTES {
            return Err(NetworkProblem::KeyForm);
        }
        Ok(())
    }

    /// Whether the network has no key.
    pub fn is_open(&self) -> bool {
        self.0.as_bytes().is_empty()
    }

    /// The key itself, for the codec and the join only.
    pub fn secret(&self) -> &[u8] {
        self.0.as_bytes()
    }
}

impl fmt::Debug for Key {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Key(..)")
    }
}

/// One saved network.
pub struct Network {
    ssid: Ssid,
    key: Key,
}

impl Network {
    const BLANK: Self = Self {
        ssid: Ssid::BLANK,
        key: Key::BLANK,
    };

    pub fn ssid(&self) -> &Ssid {
        &self.ssid
    }

    pub fn key(&self) -> &Key {
        &self.key
    }
}

impl fmt::Debug for Network {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Network(..)")
    }
}

/// A valid record of version `VERSION`.
pub struct Record {
    /// Filled from the start, without gaps.
    networks: [Option<Network>; MAX_NETWORKS],
    /// Index of the selected network, which exists.
    selected: Option<usize>,
}

impl Record {
    /// No networks, nothing selected. A save over an absent file starts here.
    pub const fn empty() -> Self {
        Self {
            networks: [const { None }; MAX_NETWORKS],
            selected: None,
        }
    }

    /// Empties the record in place and erases the names and keys it held.
    pub fn clear(&mut self) {
        for slot in &mut self.networks {
            *slot = None;
        }
        self.selected = None;
    }

    /// The networks in the order of the file.
    pub fn networks(&self) -> impl Iterator<Item = &Network> {
        self.networks.iter().flatten()
    }

    /// The network to join, if any.
    pub fn selected(&self) -> Option<&Network> {
        self.networks.get(self.selected?)?.as_ref()
    }
}

impl fmt::Debug for Record {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Record")
            .field("networks", &self.networks().count())
            .field("selected", &self.selected.is_some())
            .finish()
    }
}

/// The value the codec found for `ssid`, `key` or `selected`.
#[derive(Copy, Clone)]
pub enum Value<'a> {
    /// The field is not there. Allowed for `key` and `selected`.
    Missing,
    /// Allowed for `selected`.
    Null,
    /// A string, with its escapes resolved as MicroPython does. The codec has
    /// checked that MicroPython accepts its bytes, and reported
    /// `Malformed::NotJson` if not.
    Text(&'a [u8]),
    /// Any other JSON type.
    Other,
}

impl fmt::Debug for Value<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::Missing => "Missing",
            Self::Null => "Null",
            Self::Text(_) => "Text(..)",
            Self::Other => "Other",
        })
    }
}

/// Builds a record field by field. Report every network once and in the order
/// of the list, through `network` or `refuse_network`.
///
/// A record is changed by building its successor from its networks.
///
/// `Builder::new` holds the record it builds. `Builder::on` builds in a record
/// of the caller, so that no name and no key passes over the stack.
pub struct Builder<R = Record> {
    record: R,
    /// Networks reported so far, refused ones included. Stops at `MAX_NETWORKS`.
    count: usize,
    refused: Option<Malformed>,
}

impl Builder {
    pub const fn new() -> Self {
        Self {
            record: Record::empty(),
            count: 0,
            refused: None,
        }
    }

    /// The record, or the one reason to report, as `settle`.
    pub fn finish(
        mut self,
        version: Option<u32>,
        selected: Value<'_>,
    ) -> Result<Record, Malformed> {
        self.settle(version, selected)?;
        Ok(self.record)
    }
}

impl<'a> Builder<&'a mut Record> {
    /// Builds in `record`, which loses what it held.
    pub fn on(record: &'a mut Record) -> Self {
        record.clear();
        Self {
            record,
            count: 0,
            refused: None,
        }
    }
}

impl<R: BorrowMut<Record>> Builder<R> {
    /// Report a problem the codec found. `finish` then fails.
    pub fn refuse(&mut self, reason: Malformed) {
        self.refused = Some(match self.refused {
            Some(earlier) => earlier.min(reason),
            None => reason,
        });
    }

    /// The next network of the list.
    pub fn network(&mut self, ssid: Value<'_>, key: Value<'_>) {
        self.place(|earlier| {
            let Value::Text(ssid) = ssid else {
                return Err(NetworkProblem::SsidNotString);
            };
            Ssid::check(ssid)?;
            let key = match key {
                Value::Missing => &[][..],
                Value::Text(key) => key,
                Value::Null | Value::Other => return Err(NetworkProblem::KeyNotString),
            };
            Key::check(key)?;
            if earlier.networks().any(|n| n.ssid.as_bytes() == ssid) {
                return Err(NetworkProblem::Repeated);
            }
            Ok((ssid, key))
        });
    }

    /// The next network of the list, in which the codec found a problem.
    pub fn refuse_network(&mut self, problem: NetworkProblem) {
        self.place(|_| Err(problem));
    }

    /// `make` gives a checked name and key, which go straight into their slot.
    fn place<'v>(
        &mut self,
        make: impl FnOnce(&Record) -> Result<(&'v [u8], &'v [u8]), NetworkProblem>,
    ) {
        let index = self.count;
        if index >= MAX_NETWORKS {
            self.refuse(Malformed::TooManyNetworks);
            return;
        }
        self.count += 1;
        let record = self.record.borrow_mut();
        match make(record) {
            Ok((ssid, key)) => {
                if let Some(slot) = record.networks.get_mut(index) {
                    let network = slot.insert(Network::BLANK);
                    network.ssid.set(ssid);
                    network.key.set(key);
                }
            }
            Err(problem) => self.refuse(Malformed::Network {
                // At most `MAX_NETWORKS`.
                position: self.count as u8,
                problem,
            }),
        }
    }

    /// Completes the record, or gives the one reason to report and empties it.
    /// `version` is `None` if `v` is missing or not a whole number.
    pub fn settle(&mut self, version: Option<u32>, selected: Value<'_>) -> Result<(), Malformed> {
        if version != Some(VERSION) {
            self.refuse(Malformed::Version);
        }
        let wanted = match selected {
            Value::Missing | Value::Null => None,
            Value::Text(ssid) => Some(ssid),
            // No SSID, so it names no network.
            Value::Other => Some(&[][..]),
        };
        let index = wanted.and_then(|ssid| {
            self.record
                .borrow()
                .networks
                .iter()
                .position(|slot| slot.as_ref().is_some_and(|n| n.ssid.as_bytes() == ssid))
        });
        if wanted.is_some() && index.is_none() {
            self.refuse(Malformed::Selection);
        }
        let record = self.record.borrow_mut();
        match self.refused {
            Some(reason) => {
                record.clear();
                Err(reason)
            }
            None => {
                record.selected = index;
                Ok(())
            }
        }
    }
}

impl Default for Builder {
    fn default() -> Self {
        Self::new()
    }
}

impl<R> fmt::Debug for Builder<R> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Builder")
            .field("networks", &self.count)
            .field("refused", &self.refused)
            .finish()
    }
}

/// The file a result came from.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Source {
    /// `wifi.json`
    Saved,
    /// `wifi.new`, left alone by an interrupted save.
    Temporary,
}

impl Source {
    /// The file name, as V1's summary gives it.
    pub const fn name(self) -> &'static str {
        match self {
            Self::Saved => "wifi.json",
            Self::Temporary => "wifi.new",
        }
    }
}

/// Why there is no record. The fixed words come from the storage code and must
/// not be taken from the file or a driver message.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Failure {
    /// Neither file exists.
    Absent,
    Malformed(Source, Malformed),
    /// Every read attempt failed. Carries the kind of error.
    Unreadable(Source, &'static str),
    /// The public volume is not mounted. Carries the state it is in.
    Unavailable(&'static str),
}

/// V1's five states.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum State {
    Ok,
    Absent,
    Malformed,
    Unreadable,
    Unavailable,
}

impl State {
    /// The name V1's summary uses.
    pub const fn name(self) -> &'static str {
        match self {
            Self::Ok => "ok",
            Self::Absent => "absent",
            Self::Malformed => "malformed",
            Self::Unreadable => "unreadable",
            Self::Unavailable => "unavailable",
        }
    }
}

/// V1's reason text. Empty for a record read from `wifi.json`. Names fields and
/// positions, never a value.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Reason(Result<Source, Failure>);

impl Reason {
    pub const fn is_empty(&self) -> bool {
        matches!(self.0, Ok(Source::Saved))
    }
}

impl fmt::Display for Reason {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self.0 {
            Ok(Source::Saved) => Ok(()),
            Ok(Source::Temporary) => f.write_str("an interrupted save left only wifi.new"),
            Err(Failure::Absent) => f.write_str("no /system/wifi.json"),
            Err(Failure::Malformed(source, Malformed::TooLarge)) => {
                write!(f, "{} {}", source.name(), Malformed::TooLarge)
            }
            Err(Failure::Malformed(source, reason)) => {
                write!(f, "{}: {reason}", source.name())
            }
            Err(Failure::Unreadable(source, error)) => write!(
                f,
                "{} unreadable after {READ_ATTEMPTS} attempts ({error})",
                source.name()
            ),
            Err(Failure::Unavailable(state)) => write!(f, "public volume {state}"),
        }
    }
}

/// One network as a summary shows it: its name and whether it has a key.
#[derive(Clone)]
pub struct NetworkSummary {
    ssid: Ssid,
    secured: bool,
}

impl NetworkSummary {
    pub fn ssid(&self) -> &Ssid {
        &self.ssid
    }

    /// Whether the network has a key.
    pub fn secured(&self) -> bool {
        self.secured
    }
}

impl fmt::Debug for NetworkSummary {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("NetworkSummary(..)")
    }
}

/// What settings and apps may know about the saved profiles. It has no key to
/// give. The names are for the screen, not for logs.
#[derive(Clone)]
pub struct Summary {
    outcome: Result<Source, Failure>,
    networks: [Option<NetworkSummary>; MAX_NETWORKS],
    selected: Option<usize>,
}

impl Summary {
    /// A record read from `source`, or just saved (`Source::Saved`).
    pub fn loaded(record: &Record, source: Source) -> Self {
        Self {
            outcome: Ok(source),
            networks: record.networks.each_ref().map(|slot| {
                slot.as_ref().map(|network| NetworkSummary {
                    ssid: network.ssid.clone(),
                    secured: !network.key.is_open(),
                })
            }),
            selected: record.selected,
        }
    }

    pub const fn failed(failure: Failure) -> Self {
        Self {
            outcome: Err(failure),
            networks: [const { None }; MAX_NETWORKS],
            selected: None,
        }
    }

    pub const fn state(&self) -> State {
        match self.outcome {
            Ok(_) => State::Ok,
            Err(Failure::Absent) => State::Absent,
            Err(Failure::Malformed(..)) => State::Malformed,
            Err(Failure::Unreadable(..)) => State::Unreadable,
            Err(Failure::Unavailable(_)) => State::Unavailable,
        }
    }

    pub const fn reason(&self) -> Reason {
        Reason(self.outcome)
    }

    pub const fn source(&self) -> Option<Source> {
        match self.outcome {
            Ok(source)
            | Err(Failure::Malformed(source, _))
            | Err(Failure::Unreadable(source, _)) => Some(source),
            Err(Failure::Absent | Failure::Unavailable(_)) => None,
        }
    }

    /// The networks in the order of the file.
    pub fn networks(&self) -> impl Iterator<Item = &NetworkSummary> {
        self.networks.iter().flatten()
    }

    pub fn selected(&self) -> Option<&NetworkSummary> {
        self.networks.get(self.selected?)?.as_ref()
    }
}

/// The log line of V1's `describe`. It has counts only.
impl fmt::Display for Summary {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "ZenibaOS: Wi-Fi settings {}", self.state().name())?;
        if self.state() == State::Ok {
            let count = self.networks().count();
            let plural = if count == 1 { "" } else { "s" };
            let selected = match self.selected() {
                None => "none selected",
                Some(network) if network.secured => "one selected (secured)",
                Some(_) => "one selected (open)",
            };
            write!(f, ", {count} network{plural} saved, {selected}")?;
        }
        if !self.reason().is_empty() {
            write!(f, ": {}", self.reason())?;
        }
        Ok(())
    }
}

impl fmt::Debug for Summary {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Summary({self})")
    }
}

// "V1 case" names a check in experiment/netconfig/test/wifi_storage.py, and
// "V1 rule" a check in zeniba_wifi.py that has no fixture of its own.
#[cfg(test)]
mod tests {
    use super::Value::{Missing, Null, Other};
    use super::*;

    const NAME_A: &[u8] = b"zeniba-synthetic-a";
    const NAME_B: &[u8] = b"zeniba-synthetic-b";
    const KEY_A: &[u8] = b"synthetic-passphrase-a";
    const PSK: &[u8] = b"0123456789abcdefABCDEF0123456789abcdefABCDEF0123456789abcdefABCD";

    fn text(bytes: &[u8]) -> Value<'_> {
        Value::Text(bytes)
    }

    /// V1's `rec()` fixture helper.
    fn rec(selected: Value<'_>, networks: &[(&[u8], &[u8])]) -> Result<Record, Malformed> {
        let mut builder = Builder::new();
        for (ssid, key) in networks {
            builder.network(text(ssid), text(key));
        }
        builder.finish(Some(VERSION), selected)
    }

    fn network_error(position: u8, problem: NetworkProblem) -> Malformed {
        Malformed::Network { position, problem }
    }

    fn one(ssid: Value<'_>, key: Value<'_>) -> Result<Record, Malformed> {
        let mut builder = Builder::new();
        builder.network(ssid, key);
        builder.finish(Some(VERSION), Null)
    }

    /// V1 case "SSID byte limit, raw PSK, open network and 63-char key" and the
    /// SSIDs of "invalid ssid/key refused with ValueError".
    #[test]
    fn ssid_is_1_to_32_bytes() {
        let e_acute = "\u{e9}";
        let valid = [
            "x".to_string(),
            "x".repeat(32),
            e_acute.repeat(16),
            "\u{20ac}".repeat(10) + "xx",
            "\u{1f600}".repeat(8),
            " ".to_string(),
        ];
        for ssid in &valid {
            let stored = Ssid::new(ssid.as_bytes()).unwrap();
            assert_eq!(stored.as_bytes(), ssid.as_bytes());
        }
        // The last three are 33 bytes, with a character across the limit.
        let invalid = [
            String::new(),
            "x".repeat(33),
            "x".repeat(300),
            e_acute.repeat(17),
            "x".repeat(31) + e_acute,
            "\u{20ac}".repeat(11),
            "x".repeat(29) + "\u{1f600}",
        ];
        for ssid in &invalid {
            assert_eq!(
                Ssid::new(ssid.as_bytes()).err(),
                Some(NetworkProblem::SsidLength)
            );
        }
    }

    /// V1 case "invalid ssid/key refused with ValueError" (`"a\nb"`).
    #[test]
    fn ssid_has_no_control_character() {
        for byte in (0..0x20).chain([0x7f]) {
            for ssid in [vec![byte], vec![b'a', byte, b'b'], vec![b'a', byte]] {
                assert_eq!(Ssid::new(&ssid).err(), Some(NetworkProblem::SsidControl));
            }
        }
        // V1 does not count the C1 controls.
        for ssid in ["\u{80}", "\u{9f}", "~", " "] {
            assert!(Ssid::new(ssid.as_bytes()).is_ok());
        }
    }

    /// V1 rule: the SSID is a MicroPython string. Python accepts these bytes
    /// from `\u` escapes or raw in the file.
    #[test]
    fn ssid_follows_micropython_strings() {
        // A lone surrogate, a surrogate pair and a four-byte value above the
        // Unicode range.
        for ssid in [
            &b"\xed\xa0\x80"[..],
            b"\xed\xa0\xbd\xed\xb8\x80",
            b"\xf5\x80\x80\x80",
        ] {
            assert!(Ssid::new(ssid).is_ok());
        }
        // Overlong forms of NUL and DEL.
        for ssid in [&b"\xc0\x80"[..], b"\xe0\x80\x80", b"\xc1\xbf"] {
            assert_eq!(Ssid::new(ssid).err(), Some(NetworkProblem::SsidControl));
        }
    }

    /// V1 rule: `json.loads` raises for a string that MicroPython refuses, in
    /// any place, and the reason is "not JSON". The codec reports that. It wins
    /// over what this module finds in the same bytes, reported before or after.
    #[test]
    fn strings_micropython_refuses_are_not_json() {
        // Stray, missing and replaced continuation bytes, and bad lead bytes.
        for bytes in [
            &b"\x80"[..],
            b"a\xc3",
            b"\xe2\x82",
            b"\xc3a",
            b"\xf8\x80\x80\x80",
            b"\xf8\x80\x80\x80\x80",
            b"\xff",
        ] {
            assert_eq!(chars(bytes, |_| ()), None);
            for (ssid, key, selected) in [
                (bytes, KEY_A, Null),
                (NAME_A, bytes, Null),
                (NAME_A, KEY_A, text(bytes)),
            ] {
                for codec_first in [true, false] {
                    let mut builder = Builder::new();
                    if codec_first {
                        builder.refuse(Malformed::NotJson);
                    }
                    builder.network(text(ssid), text(key));
                    if !codec_first {
                        builder.refuse(Malformed::NotJson);
                    }
                    assert_eq!(
                        builder.finish(Some(VERSION), selected).err(),
                        Some(Malformed::NotJson)
                    );
                }
            }
            // Not V1 reasons: the fallback for a caller that skips the check
            // still makes no SSID and no key of these bytes.
            assert_eq!(Ssid::new(bytes).err(), Some(NetworkProblem::SsidNotString));
            let key = [bytes, b"xxxxxxxx"].concat();
            assert_eq!(Key::new(&key).err(), Some(NetworkProblem::KeyForm));
        }
    }

    /// V1 cases "SSID byte limit, raw PSK, open network and 63-char key" and
    /// "invalid ssid/key refused with ValueError".
    #[test]
    fn key_is_empty_a_passphrase_or_a_psk() {
        for length in [0, 8, 63] {
            let key = vec![b'x'; length];
            let stored = Key::new(&key).unwrap();
            assert_eq!(stored.secret(), key);
            assert_eq!(stored.is_open(), length == 0);
        }
        assert_eq!(Key::new(PSK).unwrap().secret(), PSK);
        assert!(Key::new(b" ~ ~ ~ ~").is_ok());

        // V1 counts characters and takes their value as `ord` gives it, so
        // overlong forms of printable ASCII pass and count once.
        let overlong_a: &[u8] = b"\xf0\x80\x81\xa1";
        for key in [
            b"\xc0\xa0xxxxxxx".to_vec(),
            overlong_a.repeat(8),
            overlong_a.repeat(63),
        ] {
            assert_eq!(Key::new(&key).unwrap().secret(), key);
        }
        for key in [
            overlong_a.repeat(7),
            overlong_a.repeat(64),
            b"\xc0\x80xxxxxxx".to_vec(),
        ] {
            assert_eq!(Key::new(&key).err(), Some(NetworkProblem::KeyForm));
        }

        let mut nearly_psk = PSK.to_vec();
        nearly_psk[63] = b'g';
        let invalid: [&[u8]; 10] = [
            &[b'a'; 1],
            &[b'a'; 7],
            &[b'x'; 64],
            &[b'g'; 64],
            &nearly_psk,
            &[b'a'; 65],
            &[b'a'; 300],
            b"short",
            b"tab\tin-key",
            b"del\x7fin-key",
        ];
        for key in invalid {
            assert_eq!(Key::new(key).err(), Some(NetworkProblem::KeyForm));
        }
        // Not ASCII: 10 characters, 64 bytes in 32 characters, and 64 characters.
        for key in [
            "\u{fc}".repeat(10),
            "\u{fc}".repeat(32),
            "\u{ff11}".repeat(64),
        ] {
            assert_eq!(
                Key::new(key.as_bytes()).err(),
                Some(NetworkProblem::KeyForm)
            );
        }
    }

    /// V1 cases "several networks" and "selected_config() for system code".
    #[test]
    fn record_keeps_networks_and_selection() {
        let record = rec(
            text(NAME_B),
            &[(NAME_A, KEY_A), (NAME_B, b""), (b"c", PSK), (b"d", KEY_A)],
        )
        .unwrap();
        let stored: Vec<_> = record
            .networks()
            .map(|network| (network.ssid().as_bytes(), network.key().secret()))
            .collect();
        assert_eq!(
            stored,
            [
                (NAME_A, KEY_A),
                (NAME_B, &b""[..]),
                (&b"c"[..], PSK),
                (&b"d"[..], KEY_A)
            ]
        );
        let selected = record.selected().unwrap();
        assert_eq!(selected.ssid().as_bytes(), NAME_B);
        assert!(selected.key().is_open());
    }

    /// V1 rule: `networks` and `selected` may be missing, and `selected` null.
    #[test]
    fn record_may_be_empty_or_unselected() {
        for selected in [Missing, Null] {
            let empty = Builder::new().finish(Some(VERSION), selected).unwrap();
            assert_eq!(empty.networks().count(), 0);
            assert!(empty.selected().is_none());
            let record = rec(selected, &[(NAME_A, KEY_A)]).unwrap();
            assert_eq!(record.networks().count(), 1);
            assert!(record.selected().is_none());
        }
        assert_eq!(Record::empty().networks().count(), 0);
        assert!(Record::empty().selected().is_none());
    }

    /// V1 case "version 2", and the V1 rule that `v` is required.
    #[test]
    fn version_is_1() {
        for version in [None, Some(0), Some(2), Some(u32::MAX)] {
            assert_eq!(
                Builder::new().finish(version, Null).err(),
                Some(Malformed::Version)
            );
        }
    }

    /// V1 case "selected missing", and the V1 rule that a value of another type
    /// names no network.
    #[test]
    fn selection_names_a_network() {
        for selected in [text(NAME_B), text(b""), text(b"zeniba-synthetic-"), Other] {
            assert_eq!(
                rec(selected, &[(NAME_A, KEY_A)]).err(),
                Some(Malformed::Selection)
            );
            assert_eq!(rec(selected, &[]).err(), Some(Malformed::Selection));
        }
    }

    /// V1 case "duplicate". SSIDs compare by bytes, keys do not matter.
    #[test]
    fn ssid_is_unique() {
        assert_eq!(
            rec(Null, &[(NAME_A, KEY_A), (NAME_A, KEY_A)]).err(),
            Some(network_error(2, NetworkProblem::Repeated))
        );
        assert_eq!(
            rec(Null, &[(NAME_A, KEY_A), (NAME_B, b""), (NAME_A, b"")]).err(),
            Some(network_error(3, NetworkProblem::Repeated))
        );
        assert!(rec(Null, &[(b"a", b""), (b"A", b""), (b"a ", b"")]).is_ok());
    }

    /// V1 cases "too many" and "a fifth network is refused".
    #[test]
    fn record_has_at_most_four_networks() {
        let five: [(&[u8], &[u8]); 5] = [
            (b"n0", b""),
            (b"n1", b""),
            (b"n2", b""),
            (b"n3", b""),
            (b"n4", b""),
        ];
        assert!(rec(Null, &five[..4]).is_ok());
        assert_eq!(rec(Null, &five).err(), Some(Malformed::TooManyNetworks));

        let mut many = Builder::new();
        for _ in 0..1000 {
            many.refuse_network(NetworkProblem::NotObject);
        }
        assert_eq!(
            many.finish(Some(VERSION), Null).err(),
            Some(Malformed::TooManyNetworks)
        );
    }

    /// V1 cases "bad key", "bad ssid" and the non-string SSID and key of
    /// "invalid ssid/key refused with ValueError".
    #[test]
    fn network_fields_are_checked() {
        let cases = [
            (Missing, Missing, NetworkProblem::SsidNotString),
            (Null, Missing, NetworkProblem::SsidNotString),
            (Other, Missing, NetworkProblem::SsidNotString),
            (text(&[b'x'; 40]), Missing, NetworkProblem::SsidLength),
            (text(b"a\nb"), Missing, NetworkProblem::SsidControl),
            (text(NAME_A), Null, NetworkProblem::KeyNotString),
            (text(NAME_A), Other, NetworkProblem::KeyNotString),
            (text(NAME_A), text(b"short"), NetworkProblem::KeyForm),
            // The SSID comes first.
            (text(b""), text(b"short"), NetworkProblem::SsidLength),
        ];
        for (ssid, key, problem) in cases {
            assert_eq!(one(ssid, key).err(), Some(network_error(1, problem)));
        }
        // A missing key means an open network.
        let open = one(text(NAME_A), Missing).unwrap();
        assert!(open.networks().next().unwrap().key().is_open());
    }

    /// V1 cases "not JSON", "not an object", "unknown field", "oversized",
    /// "empty" and "top-level typo": what the codec reports reaches the result.
    #[test]
    fn codec_reasons_are_kept() {
        for reason in [
            Malformed::TooLarge,
            Malformed::NotJson,
            Malformed::NotObject,
            Malformed::UnknownField,
            Malformed::NetworksNotList,
        ] {
            let mut builder = Builder::new();
            builder.network(text(NAME_A), text(KEY_A));
            builder.refuse(reason);
            assert_eq!(
                builder.finish(Some(VERSION), text(NAME_A)).err(),
                Some(reason)
            );
        }
        for problem in [NetworkProblem::NotObject, NetworkProblem::UnknownField] {
            let mut builder = Builder::new();
            builder.network(text(NAME_A), text(KEY_A));
            builder.refuse_network(problem);
            builder.network(text(NAME_B), text(KEY_A));
            assert_eq!(
                builder.finish(Some(VERSION), Null).err(),
                Some(network_error(2, problem))
            );
        }
    }

    /// V1 rule: the checks run in a fixed order and the first failure counts.
    #[test]
    fn first_reason_of_v1_wins() {
        let order = [
            Malformed::TooLarge,
            Malformed::NotJson,
            Malformed::NotObject,
            Malformed::UnknownField,
            Malformed::Version,
            Malformed::NetworksNotList,
            Malformed::TooManyNetworks,
            network_error(1, NetworkProblem::NotObject),
            network_error(1, NetworkProblem::UnknownField),
            network_error(1, NetworkProblem::SsidNotString),
            network_error(1, NetworkProblem::SsidLength),
            network_error(1, NetworkProblem::SsidControl),
            network_error(1, NetworkProblem::KeyNotString),
            network_error(1, NetworkProblem::KeyForm),
            network_error(1, NetworkProblem::Repeated),
            network_error(2, NetworkProblem::NotObject),
            Malformed::Selection,
        ];
        for (index, &first) in order.iter().enumerate() {
            for &second in &order[index..] {
                for pair in [[first, second], [second, first]] {
                    let mut builder = Builder::new();
                    builder.refuse(pair[0]);
                    builder.refuse(pair[1]);
                    assert_eq!(builder.finish(Some(VERSION), Null).err(), Some(first));
                }
            }
        }

        // The same through the fields, with a fifth network after bad ones.
        let bad: (&[u8], &[u8]) = (b"", b"short");
        let mut builder = Builder::new();
        builder.network(text(bad.0), text(bad.1));
        builder.network(text(NAME_A), text(bad.1));
        assert_eq!(
            builder.finish(Some(VERSION), Other).err(),
            Some(network_error(1, NetworkProblem::SsidLength))
        );
        assert_eq!(
            rec(Other, &[bad; 5]).err(),
            Some(Malformed::TooManyNetworks)
        );
        let mut builder = Builder::new();
        builder.network(text(bad.0), text(bad.1));
        assert_eq!(
            builder.finish(Some(2), Other).err(),
            Some(Malformed::Version)
        );
    }

    /// V1 rule: the exact reasons of `_decode`, `_ssid_problem` and
    /// `_key_problem`.
    #[test]
    fn reason_texts_are_those_of_v1() {
        let cases = [
            (Malformed::NotJson, "not JSON"),
            (Malformed::NotObject, "not a JSON object"),
            (
                Malformed::UnknownField,
                "unknown top-level field (allowed: v, selected, networks)",
            ),
            (Malformed::Version, "v is not 1"),
            (Malformed::NetworksNotList, "networks is not a list"),
            (Malformed::TooManyNetworks, "more than 4 networks"),
            (
                network_error(1, NetworkProblem::NotObject),
                "network 1: not an object",
            ),
            (
                network_error(2, NetworkProblem::UnknownField),
                "network 2: unknown field (allowed: ssid, key)",
            ),
            (
                network_error(3, NetworkProblem::SsidNotString),
                "network 3: ssid is not a string",
            ),
            (
                network_error(4, NetworkProblem::SsidLength),
                "network 4: ssid is not 1 to 32 bytes",
            ),
            (
                network_error(1, NetworkProblem::SsidControl),
                "network 1: ssid contains a control character",
            ),
            (
                network_error(1, NetworkProblem::KeyNotString),
                "network 1: key is not a string",
            ),
            (
                network_error(1, NetworkProblem::KeyForm),
                "network 1: key is not empty, 8 to 63 printable ASCII characters or 64 hex digits",
            ),
            (
                network_error(2, NetworkProblem::Repeated),
                "network 2: ssid repeats an earlier network",
            ),
            (
                Malformed::Selection,
                "selected does not name a saved network",
            ),
        ];
        for (reason, expected) in cases {
            assert_eq!(reason.to_string(), expected);
            let summary = Summary::failed(Failure::Malformed(Source::Saved, reason));
            assert_eq!(
                summary.reason().to_string(),
                format!("wifi.json: {expected}")
            );
        }
        let large = Failure::Malformed(Source::Temporary, Malformed::TooLarge);
        assert_eq!(
            Summary::failed(large).reason().to_string(),
            "wifi.new larger than 2048 bytes"
        );
    }

    /// V1 cases "save returns the new summary" and "boot line has counts only".
    #[test]
    fn summary_of_a_record() {
        let record = rec(text(NAME_A), &[(NAME_A, KEY_A), (NAME_B, b"")]).unwrap();
        let summary = Summary::loaded(&record, Source::Saved);
        assert_eq!(summary.state(), State::Ok);
        assert_eq!(summary.source(), Some(Source::Saved));
        assert!(summary.reason().is_empty());
        assert_eq!(summary.reason().to_string(), "");
        let networks: Vec<_> = summary
            .networks()
            .map(|network| (network.ssid().as_bytes(), network.secured()))
            .collect();
        assert_eq!(networks, [(NAME_A, true), (NAME_B, false)]);
        assert_eq!(summary.selected().unwrap().ssid().as_bytes(), NAME_A);
        assert_eq!(
            summary.to_string(),
            "ZenibaOS: Wi-Fi settings ok, 2 networks saved, one selected (secured)"
        );

        let record = rec(text(NAME_B), &[(NAME_B, b"")]).unwrap();
        let summary = Summary::loaded(&record, Source::Temporary);
        assert_eq!(summary.source(), Some(Source::Temporary));
        assert_eq!(
            summary.to_string(),
            "ZenibaOS: Wi-Fi settings ok, 1 network saved, one selected (open): \
             an interrupted save left only wifi.new"
        );
        assert_eq!(
            Summary::loaded(&Record::empty(), Source::Saved).to_string(),
            "ZenibaOS: Wi-Fi settings ok, 0 networks saved, none selected"
        );
    }

    /// V1 cases "absent: one log line", "persistent read errors: unreadable",
    /// "corrupt public: unavailable" and "malformed: the reason, no content"
    /// (wifi_boot.py).
    #[test]
    fn summary_of_a_failure() {
        let cases = [
            (
                Failure::Absent,
                State::Absent,
                None,
                "absent: no /system/wifi.json",
            ),
            (
                Failure::Malformed(Source::Saved, Malformed::NotJson),
                State::Malformed,
                Some(Source::Saved),
                "malformed: wifi.json: not JSON",
            ),
            (
                Failure::Unreadable(Source::Temporary, "OSError"),
                State::Unreadable,
                Some(Source::Temporary),
                "unreadable: wifi.new unreadable after 3 attempts (OSError)",
            ),
            (
                Failure::Unavailable("released"),
                State::Unavailable,
                None,
                "unavailable: public volume released",
            ),
        ];
        for (failure, state, source, line) in cases {
            let summary = Summary::failed(failure);
            assert_eq!(summary.state(), state);
            assert_eq!(summary.source(), source);
            assert_eq!(summary.networks().count(), 0);
            assert!(summary.selected().is_none());
            assert_eq!(
                summary.to_string(),
                format!("ZenibaOS: Wi-Fi settings {line}")
            );
        }
    }

    /// V1 cases "the summary carries no key" and `no_secret`.
    #[test]
    fn output_shows_no_name_and_no_key() {
        let mut builder = Builder::new();
        builder.network(text(NAME_A), text(KEY_A));
        builder.network(text(NAME_B), text(PSK));
        let mut output = vec![format!("{builder:?}")];
        let record = builder.finish(Some(VERSION), text(NAME_A)).unwrap();
        let summary = Summary::loaded(&record, Source::Saved);
        let network = record.selected().unwrap();
        output.extend([
            format!("{record:?}"),
            format!("{network:?}"),
            format!("{:?}", network.ssid()),
            format!("{:?}", network.key()),
            format!("{:?}", text(KEY_A)),
            format!("{summary:?}"),
            format!("{summary}"),
            format!("{:?}", summary.selected()),
            format!("{:?}", summary.reason()),
            format!("{record:#?}"),
        ]);
        assert_eq!(output[0], "Builder { networks: 2, refused: None }");
        assert_eq!(output[1], "Record { networks: 2, selected: true }");
        assert_eq!(
            output[2..6],
            ["Network(..)", "Ssid(..)", "Key(..)", "Text(..)"]
        );

        let mut refused = Builder::new();
        refused.network(text(NAME_A), text(b"short"));
        output.push(format!("{refused:?}"));
        output.push(format!("{:?}", refused.finish(Some(VERSION), Null)));

        for shown in &output {
            for value in [NAME_A, NAME_B, KEY_A, PSK, b"short"] {
                assert!(!shown.contains(core::str::from_utf8(value).unwrap()));
                // As a list of numbers, which a derived Debug would print.
                let first_bytes = format!("{}, {}", value[0], value[1]);
                assert!(!shown.contains(&first_bytes));
            }
        }
    }

    /// `Drop` calls the same function. Reading memory after a drop would need
    /// unsafe code.
    #[test]
    fn erase_clears_every_byte() {
        let mut key = Key::new(PSK).unwrap();
        key.0.erase();
        assert_eq!(key.0.bytes, [0; KEY_BYTES]);
        assert_eq!(key.0.len, 0);
        assert!(core::mem::needs_drop::<Record>());
    }

    #[test]
    fn a_record_filled_in_place_keeps_nothing_of_the_old_one() {
        let mut record = rec(text(NAME_A), &[(NAME_A, KEY_A), (NAME_B, PSK)]).unwrap();
        let mut builder = Builder::on(&mut record);
        builder.network(text(b"n"), text(b"8 digits"));
        builder.settle(Some(VERSION), text(b"n")).unwrap();
        assert_eq!(record.networks().count(), 1);
        let network = record.selected().unwrap();
        assert_eq!(network.ssid.0.bytes[1..], [0; SSID_MAX - 1]);
        assert_eq!(network.key.secret(), b"8 digits");
        assert_eq!(network.key.0.bytes[8..], [0; KEY_BYTES - 8]);
        // A refused one is empty.
        let mut builder = Builder::on(&mut record);
        builder.network(text(NAME_A), text(KEY_A));
        assert_eq!(builder.settle(None, Null), Err(Malformed::Version));
        assert_eq!(record.networks().count(), 0);
        assert!(record.selected().is_none());
    }

    /// The way N20 will change a record: feed the networks to a new builder.
    #[test]
    fn record_can_be_rebuilt_from_its_parts() {
        let old = rec(text(NAME_A), &[(NAME_A, KEY_A), (NAME_B, b"")]).unwrap();
        let mut builder = Builder::new();
        for network in old.networks() {
            builder.network(
                text(network.ssid().as_bytes()),
                text(network.key().secret()),
            );
        }
        builder.network(text(b"c"), text(PSK));
        let new = builder.finish(Some(VERSION), text(b"c")).unwrap();
        assert_eq!(new.networks().count(), 3);
        assert_eq!(new.selected().unwrap().key().secret(), PSK);
    }
}
