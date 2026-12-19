// SPDX-License-Identifier: Apache-2.0
//! TCP admission: which connections the service accepts, and how much each
//! may hold, so that legacy transfers and system use always find capacity and
//! slow or surplus peers are refused or ended in a predictable way.
//!
//! See "Capacity and release criteria" in `docs/network-design.md` and the
//! N55 results in `experiment/netnative/pools/README.md`.
//!
//! # Classes and the PCB pool
//!
//! Every TCP control block (PCB) the service may use is counted here, by
//! class:
//!
//! - **Pending**: a SYN was admitted and lwIP allocated a PCB, but no app has
//!   accepted it. One total for all listeners.
//! - **Durable**: an accepted or outbound app peer that may live long. At most
//!   `durable_max` in total (four), also across listeners, and
//!   `owner_durable_max` per owner.
//! - **Transient**: a short HTTP or probe connection. It has its own slot, so
//!   it still fits when four durable peers exist. A durable peer never uses
//!   it, and a transient peer never uses a durable slot. `promote` turns a
//!   transient peer into a durable one only if a durable slot is free.
//! - **Legacy**: a V1 HTTPS transfer. `legacy_reserve` PCBs are kept for it.
//! - **System**: the service's own use. `system_reserve` PCBs are kept for it.
//! - **Closing**: a PCB that is shutting down but still holds lwIP storage.
//!   It is not an entry. A closing legacy PCB keeps its place in the legacy
//!   reserve. Any other closing PCB is counted with system use, so the system
//!   reserve is where the model's one closing PCB fits.
//!
//! A new entry is admitted only if the PCBs it commits fit: the pending,
//! durable and transient entries, plus the larger of the legacy entries (with
//! their closing PCBs) and the legacy reserve, plus the larger of the system
//! entries (with the other closing PCBs) and the system reserve, stay within `pcbs`. So normal clients
//! cannot reach reserved PCBs, even when SYNs arrive before accept.
//!
//! Refusal never evicts a live peer. A refused SYN is not allocated at all.
//! A refused accept leaves the pending entry untouched; the caller aborts that
//! PCB and calls `release`. The refusal order is fixed and listed on
//! [`Refusal`], so the same load gives the same answer.
//!
//! # Memory held per peer
//!
//! A class has a receive limit (the bytes a stream may queue for the reader)
//! and a window (the largest chain lwIP may hand over before the callback
//! sees it). The first chain offered to an empty stream is always kept, so a
//! stream holds up to `max(limit, window)` bytes, and one retained
//! `refused_data` chain stays outside the receive table's own pbuf count
//! (N55). `Config::pbuf_demand` charges every class the pbufs for that ceiling
//! (`ceil(bytes / mss) + 1`) at full caps and `Config::check` requires it to
//! fit the pool minus `pbuf_spare`. The class caps then keep the charge inside
//! the pool, so no admission needs a pbuf refusal of its own;
//! `pbufs_charged` reports the current charge.
//!
//! Legacy streams keep a limit of at least `tcp_wnd`: a smaller one made a
//! stalled transfer end with code 9 in N55.
//!
//! Unacknowledged transmit bytes are capped per peer and in total
//! (`tx_allow`). A peer that never ACKs otherwise holds heap blocks until a
//! healthy peer starves.
//!
//! # Slow peers
//!
//! Pending and transient entries carry a deadline that restarts on
//! `progress`. A durable peer is on a deadline only while the caller marks it
//! waiting (`set_waiting`): it owes bytes the peer does not take, or holds
//! unread bytes the app does not read. `expired` lists the entries past their
//! deadline. This module ends nothing itself: the caller aborts the PCB, then
//! calls `release`. Legacy and system entries have no deadline here; their own
//! machines bound them.
//!
//! # Host evidence and target budgets
//!
//! The `EVIDENCE_*` constants are results of the N55 host experiment: a
//! synthetic stack on the pinned lwIP core, no hardware, host heap layout. They
//! are tested sufficient points, not minima. [`Config::TARGET`] holds target
//! budgets. Its PCB, pool, segment and heap figures are the tested ones. Its
//! durable window of 3,200 bytes is not a host result: lwIP announces
//! `TCP_WND` unless the binding lowers the window of a durable PCB, and N55
//! measured four stalled durable peers holding 20,000 bytes at the full window.
//! Until the binding limits the window, the host configuration fails
//! `Config::check` with `ConfigError::PbufCeiling`. The 48-pbuf pool then
//! relies on peers not all stalling at once (peak 42 in the full model), which
//! is not a guarantee. Nothing here has run on hardware.
//!
//! # Caller duties
//!
//! - **Serialization.** The table has no lock. Core 0 owns it, as for
//!   [`Handles`], or the caller serializes every call.
//! - **Owner.** `Owner` comes from the runtime, never from a guest argument.
//!   Classes `Legacy` and `System` come from the binding, never from a guest.
//! - **Before allocating.** Call `admit_pending` or `admit` before lwIP
//!   allocates a PCB, and `release` the entry if the allocation then fails.
//!   The entry is the reservation: nothing else is rolled back.
//! - **Lifecycle.** At an interface epoch change call `release_old_interface`
//!   first, then `begin_close` or abort each visited PCB. When an instance
//!   stops call `release_owner`. After a VM reset call `reset` once every PCB
//!   was aborted or closed, with an epoch no identity still carries.
//! - **Closing.** `begin_close` frees the entry and counts the PCB as closing,
//!   and returns the pot to pass to `closed` when lwIP frees that PCB. `release` is for a PCB that is
//!   already gone or was aborted.

use super::abi::{Identity, STATUS_INVALID, STATUS_NO_SPACE, STATUS_STALE, Status};
use super::handles::{Handles, Owner};

/// Tested sufficient PCB pool (`MEMP_NUM_TCP_PCB`) in N55 (host evidence).
pub const EVIDENCE_TCP_PCBS: u16 = 10;
/// Tested sufficient `PBUF_POOL_SIZE` for the full model (host evidence). 24
/// pbufs with 32 segments, and 32 with 32 or 48 segments, failed.
pub const EVIDENCE_POOL_PBUFS: u16 = 48;
/// Tested sufficient `MEMP_NUM_TCP_SEG` for the full model (host evidence).
pub const EVIDENCE_TCP_SEGS: u16 = 64;
/// Tested sufficient lwIP heap for the full model with two transfers (host
/// evidence). The 8,000 B heap gave 12 allocation failures; this one gave 0
/// at a peak of 12,568 B in host layout.
pub const EVIDENCE_HEAP_BYTES: u32 = 16_000;
/// The heap that failed the full model with two transfers (host evidence).
pub const EVIDENCE_HEAP_FAILED_BYTES: u32 = 8_000;
/// Pool pbufs in use at the peak of the full model (host evidence).
pub const EVIDENCE_PEAK_POOL_PBUFS: u16 = 42;

/// What a PCB is used for. Each class has its own cap.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Class {
    /// A V1 HTTPS transfer.
    Legacy,
    /// The service's own use.
    System,
    /// A long-lived app peer.
    Durable,
    /// A short HTTP or probe connection.
    Transient,
}

/// Why a configuration is not accepted. Nothing was built.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum ConfigError {
    /// A count, size or interval that must not be zero is zero, or an
    /// interval is 2^31 ms or more.
    Zero,
    /// The table has fewer indices than `pcbs`.
    TableSmall,
    /// The reserves and class caps together need more than `pcbs`.
    Overcommit,
    /// A window is larger than `tcp_wnd`, or the legacy limit is below it.
    Window,
    /// A transmit cap is zero, or the total is below one peer.
    Transmit,
    /// The pbufs for all classes at full caps pass the pool minus the spare.
    PbufCeiling,
    /// The full model's pool or segment count is below the tested figure.
    PoolUnproven,
    /// The full model's heap is below the tested figure.
    HeapUnproven,
}

/// Why an admission was refused. Nothing changed and nothing was evicted.
///
/// For one request the first matching cause is reported, in the order the
/// variants are listed.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Refusal {
    /// The owner is from another VM epoch, or the identity is not live.
    Stale,
    /// The identity is invalid, or the entry is not in the phase the call
    /// needs.
    Invalid,
    /// The class cap is reached: pending, durable, transient, legacy or
    /// system. For a fifth durable peer this is the answer.
    ClassFull(Class),
    /// The pending cap is reached.
    PendingFull,
    /// The owner holds its share of durable peers, or of all peers.
    OwnerFull,
    /// The PCBs committed by every class and reserve leave no room.
    PoolFull,
    /// The table has no free index.
    NoIndex,
}

impl Refusal {
    /// The ABI status for a binding. Every capacity refusal is `NO_SPACE`.
    pub const fn status(self) -> Status {
        match self {
            Self::Stale => STATUS_STALE,
            Self::Invalid => STATUS_INVALID,
            _ => STATUS_NO_SPACE,
        }
    }
}

/// Limits of one admission table. Counts are `u16`, bytes `u32`, times `u32`
/// milliseconds.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Config {
    /// Active TCP PCBs the service may use.
    pub pcbs: u16,
    /// PCBs kept for legacy transfers (also their cap).
    pub legacy_reserve: u16,
    /// PCBs kept for system use and closing (also the system cap).
    pub system_reserve: u16,
    /// Pending connections, all listeners.
    pub pending_max: u16,
    /// Durable peers, all listeners.
    pub durable_max: u16,
    /// Transient connections beyond the durable peers.
    pub transient_max: u16,
    /// Durable peers of one owner.
    pub owner_durable_max: u16,
    /// Pending, durable and transient entries of one owner.
    pub owner_total_max: u16,
    /// TCP maximum segment size.
    pub mss: u32,
    /// `TCP_WND`: what a PCB announces unless the binding lowers it.
    pub tcp_wnd: u32,
    /// `PBUF_POOL_SIZE`.
    pub pool_pbufs: u16,
    /// Pool pbufs kept free of any charge.
    pub pbuf_spare: u16,
    /// `MEMP_NUM_TCP_SEG`.
    pub tcp_segs: u16,
    /// lwIP heap size.
    pub lwip_heap_bytes: u32,
    /// Receive limit of a legacy stream. At least `tcp_wnd`.
    pub legacy_rx_limit: u32,
    /// Receive limit of a durable stream.
    pub durable_rx_limit: u32,
    /// Window of a durable PCB.
    pub durable_window: u32,
    /// Receive limit of a transient stream.
    pub transient_rx_limit: u32,
    /// Window of a transient PCB.
    pub transient_window: u32,
    /// Unacknowledged transmit bytes per durable or transient peer.
    pub tx_unacked_peer: u32,
    /// Unacknowledged transmit bytes over all durable and transient peers.
    pub tx_unacked_total: u32,
    /// Deadline of a pending connection.
    pub pending_ms: u32,
    /// Deadline of a transient connection without progress.
    pub transient_ms: u32,
    /// Deadline of a durable peer that is waiting without progress.
    pub durable_stall_ms: u32,
}

impl Config {
    /// Target budget, to be confirmed on the badge.
    ///
    /// PCBs, pool, segments and heap are the N55 figures that passed on the
    /// host. The model is 4 durable, 2 legacy, 1 transient, 2 pending and 1
    /// closing, which is exactly 10. The 3,200 B durable window and 1,600 B
    /// transient window are not host results (see the module comment). The
    /// 1 KiB transmit cap per peer and the 5 s and 15 s deadlines follow the
    /// design's starting budgets.
    pub const TARGET: Self = Self {
        pcbs: 10,
        legacy_reserve: 2,
        system_reserve: 1,
        pending_max: 2,
        durable_max: 4,
        transient_max: 1,
        owner_durable_max: 4,
        owner_total_max: 6,
        mss: 800,
        tcp_wnd: 6400,
        pool_pbufs: EVIDENCE_POOL_PBUFS,
        pbuf_spare: 6,
        tcp_segs: EVIDENCE_TCP_SEGS,
        lwip_heap_bytes: EVIDENCE_HEAP_BYTES,
        legacy_rx_limit: 6400,
        durable_rx_limit: 1024,
        durable_window: 3200,
        transient_rx_limit: 1024,
        transient_window: 1600,
        tx_unacked_peer: 1024,
        tx_unacked_total: 4096,
        pending_ms: 5_000,
        transient_ms: 5_000,
        durable_stall_ms: 15_000,
    };

    /// Pbufs a stream may hold at its ceiling: the bytes in whole segments
    /// plus one for a partly filled pbuf. N55 held 6,400 B in 9 pbufs.
    const fn pbufs(&self, bytes: u32) -> u32 {
        bytes.div_ceil(self.mss) + 1
    }

    fn charge(&self, class: Class) -> u32 {
        match class {
            Class::Legacy => self.pbufs(self.legacy_rx_limit.max(self.tcp_wnd)),
            Class::Durable => self.pbufs(self.durable_rx_limit.max(self.durable_window)),
            Class::Transient => self.pbufs(self.transient_rx_limit.max(self.transient_window)),
            Class::System => 0,
        }
    }

    /// Pool pbufs charged when every class is at its cap.
    pub fn pbuf_demand(&self) -> u32 {
        u32::from(self.legacy_reserve) * self.charge(Class::Legacy)
            + u32::from(self.durable_max) * self.charge(Class::Durable)
            + u32::from(self.transient_max) * self.charge(Class::Transient)
    }

    /// Receive limit of a class, in bytes.
    pub fn rx_limit(&self, class: Class) -> u32 {
        match class {
            Class::Legacy => self.legacy_rx_limit,
            Class::Durable => self.durable_rx_limit,
            Class::Transient => self.transient_rx_limit,
            Class::System => 0,
        }
    }

    /// Window a PCB of the class must announce, in bytes.
    pub fn window(&self, class: Class) -> u32 {
        match class {
            Class::Legacy | Class::System => self.tcp_wnd,
            Class::Durable => self.durable_window,
            Class::Transient => self.transient_window,
        }
    }

    /// Whether the counts are the N55 full model: 4 durable, 2 legacy,
    /// 1 transient and 2 pending.
    fn is_full_model(&self) -> bool {
        self.durable_max >= 4
            && self.legacy_reserve >= 2
            && self.transient_max >= 1
            && self.pending_max >= 2
    }

    /// Check the configuration, in the order of [`ConfigError`].
    pub fn check(&self) -> Result<(), ConfigError> {
        let interval_ok = |ms: u32| ms != 0 && ms <= i32::MAX as u32;
        if self.pcbs == 0
            || self.mss == 0
            || self.tcp_wnd == 0
            || self.pool_pbufs == 0
            || self.pending_max == 0
            || self.durable_max == 0
            || self.owner_durable_max == 0
            || self.owner_total_max == 0
            || self.durable_rx_limit == 0
            || self.transient_rx_limit == 0
            || self.durable_window == 0
            || self.transient_window == 0
            || !interval_ok(self.pending_ms)
            || !interval_ok(self.transient_ms)
            || !interval_ok(self.durable_stall_ms)
        {
            return Err(ConfigError::Zero);
        }
        let committed = u32::from(self.pending_max)
            + u32::from(self.durable_max)
            + u32::from(self.transient_max)
            + u32::from(self.legacy_reserve)
            + u32::from(self.system_reserve);
        if committed > u32::from(self.pcbs) {
            return Err(ConfigError::Overcommit);
        }
        if self.legacy_rx_limit < self.tcp_wnd
            || self.durable_window > self.tcp_wnd
            || self.transient_window > self.tcp_wnd
        {
            return Err(ConfigError::Window);
        }
        if self.tx_unacked_peer == 0 || self.tx_unacked_total < self.tx_unacked_peer {
            return Err(ConfigError::Transmit);
        }
        let usable = u32::from(self.pool_pbufs.saturating_sub(self.pbuf_spare));
        if self.pbuf_demand() > usable {
            return Err(ConfigError::PbufCeiling);
        }
        if self.is_full_model() {
            if self.pool_pbufs < EVIDENCE_POOL_PBUFS || self.tcp_segs < EVIDENCE_TCP_SEGS {
                return Err(ConfigError::PoolUnproven);
            }
            if self.lwip_heap_bytes < EVIDENCE_HEAP_BYTES {
                return Err(ConfigError::HeapUnproven);
            }
        }
        Ok(())
    }
}

/// What a peer may hold, given to the binding when an entry goes live.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub struct Grant {
    /// The entry's identity.
    pub identity: Identity,
    /// The class it was admitted as.
    pub class: Class,
    /// Bytes the receive table may queue for the reader.
    pub rx_limit: u32,
    /// Window the PCB must announce.
    pub window: u32,
    /// Unacknowledged transmit bytes allowed for this peer.
    pub tx_unacked: u32,
}

/// Which pot a closing PCB is counted in.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Closing {
    /// It was a legacy transfer and keeps its place in the legacy reserve.
    Legacy,
    /// Any other class. Counted with system use.
    Other,
}

/// Why an entry is past its deadline.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Expired {
    /// A connection nobody accepted.
    Pending,
    /// A short connection without progress.
    Transient,
    /// A durable peer that was waiting without progress.
    Durable,
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Phase {
    Pending,
    Live(Class),
}

#[derive(Copy, Clone)]
struct Slot {
    identity: Identity,
    owner: Owner,
    phase: Phase,
    /// Start of the current wait, in wrapping milliseconds.
    since: u32,
    waiting: bool,
    unacked: u32,
}

/// A fixed table of `N` entries, at least `Config::pcbs`.
pub struct Admission<const N: usize> {
    config: Config,
    handles: Handles<N>,
    slots: [Option<Slot>; N],
    closing_legacy: u16,
    closing_other: u16,
}

impl<const N: usize> Admission<N> {
    /// An empty table for one VM epoch.
    pub fn new(config: Config, vm_epoch: u32) -> Result<Self, ConfigError> {
        config.check()?;
        if N < usize::from(config.pcbs) {
            return Err(ConfigError::TableSmall);
        }
        Ok(Self {
            config,
            handles: Handles::new(vm_epoch),
            slots: [None; N],
            closing_legacy: 0,
            closing_other: 0,
        })
    }

    /// The configuration in force.
    pub fn config(&self) -> &Config {
        &self.config
    }

    fn live(&self) -> impl Iterator<Item = &Slot> {
        self.slots.iter().flatten()
    }

    fn count(&self, matches: impl Fn(&Slot) -> bool) -> u16 {
        self.live().filter(|slot| matches(slot)).count() as u16
    }

    /// Entries of a phase.
    pub fn count_pending(&self) -> u16 {
        self.count(|s| s.phase == Phase::Pending)
    }

    /// Entries of a class.
    pub fn count_class(&self, class: Class) -> u16 {
        self.count(|s| s.phase == Phase::Live(class))
    }

    /// PCBs shutting down that still hold lwIP storage.
    pub fn closing(&self) -> u16 {
        self.closing_legacy + self.closing_other
    }

    /// PCBs the table has committed, with reserves counted in full.
    pub fn committed(&self) -> u32 {
        self.committed_with(None)
    }

    /// Pbufs charged to live entries.
    pub fn pbufs_charged(&self) -> u32 {
        self.live()
            .map(|slot| match slot.phase {
                Phase::Pending => 0,
                Phase::Live(class) => self.config.charge(class),
            })
            .sum()
    }

    /// Unacknowledged transmit bytes over all entries.
    pub fn unacked_total(&self) -> u32 {
        self.live().map(|slot| slot.unacked).sum()
    }

    /// Entries of `owner` that count toward the owner caps.
    fn owner_counts(&self, owner: Owner) -> (u16, u16) {
        let mut total = 0;
        let mut durable = 0;
        for slot in self.live().filter(|slot| slot.owner == owner) {
            match slot.phase {
                Phase::Pending | Phase::Live(Class::Transient) => total += 1,
                Phase::Live(Class::Durable) => {
                    total += 1;
                    durable += 1;
                }
                Phase::Live(_) => {}
            }
        }
        (total, durable)
    }

    fn slot(&self, identity: Identity) -> Result<(usize, Slot), Refusal> {
        let index = self.handles.check(identity).map_err(refusal)?;
        self.slots
            .get(index)
            .copied()
            .flatten()
            .map(|slot| (index, slot))
            .ok_or(Refusal::Stale)
    }

    /// Checks for a PCB added as `class`, or an entry in phase `was` that
    /// becomes `class`.
    fn check_class(&self, owner: Owner, class: Class, was: Option<Phase>) -> Result<(), Refusal> {
        let cfg = &self.config;
        let (cap, used) = match class {
            Class::Legacy => (cfg.legacy_reserve, self.count_class(Class::Legacy)),
            Class::System => (cfg.system_reserve, self.count_class(Class::System)),
            Class::Durable => (cfg.durable_max, self.count_class(Class::Durable)),
            Class::Transient => (cfg.transient_max, self.count_class(Class::Transient)),
        };
        if used >= cap {
            return Err(Refusal::ClassFull(class));
        }
        let (total, durable) = self.owner_counts(owner);
        let counted = matches!(class, Class::Durable | Class::Transient);
        // A pending or transient entry already counts toward the owner total.
        let already = matches!(
            was,
            Some(Phase::Pending) | Some(Phase::Live(Class::Transient))
        );
        if counted {
            if !already && total >= cfg.owner_total_max {
                return Err(Refusal::OwnerFull);
            }
            if class == Class::Durable && durable >= cfg.owner_durable_max {
                return Err(Refusal::OwnerFull);
            }
        }
        // The PCB pool: only a new PCB, or a class that commits differently.
        if was.is_none() {
            let after = self.committed_with(Some(Phase::Live(class)));
            if after > u32::from(cfg.pcbs) {
                return Err(Refusal::PoolFull);
            }
        }
        Ok(())
    }

    /// `committed` after one more PCB in `phase`.
    fn committed_with(&self, phase: Option<Phase>) -> u32 {
        let cfg = &self.config;
        let count = |c| self.count_class(c);
        let add = |c| u16::from(phase == Some(Phase::Live(c)));
        let legacy = (count(Class::Legacy) + add(Class::Legacy) + self.closing_legacy)
            .max(cfg.legacy_reserve);
        let system = (count(Class::System) + self.closing_other + add(Class::System))
            .max(cfg.system_reserve);
        u32::from(self.count_pending() + u16::from(phase == Some(Phase::Pending)))
            + u32::from(count(Class::Durable) + add(Class::Durable))
            + u32::from(count(Class::Transient) + add(Class::Transient))
            + u32::from(legacy)
            + u32::from(system)
    }

    /// Admit a connection that lwIP is about to allocate for an incoming SYN.
    /// Call it before the PCB exists. It is pending until `accept`.
    pub fn admit_pending(
        &mut self,
        owner: Owner,
        interface_epoch: u32,
        now_ms: u32,
    ) -> Result<Identity, Refusal> {
        let cfg = self.config;
        if self.count_pending() >= cfg.pending_max {
            return Err(Refusal::PendingFull);
        }
        let (total, _) = self.owner_counts(owner);
        if total >= cfg.owner_total_max {
            return Err(Refusal::OwnerFull);
        }
        if self.committed_with(Some(Phase::Pending)) > u32::from(cfg.pcbs) {
            return Err(Refusal::PoolFull);
        }
        self.insert(owner, interface_epoch, Phase::Pending, now_ms)
    }

    /// Admit a PCB that is not pending: an outbound connection, a legacy
    /// transfer or system use. Call it before the PCB is allocated.
    pub fn admit(
        &mut self,
        class: Class,
        owner: Owner,
        interface_epoch: u32,
        now_ms: u32,
    ) -> Result<Grant, Refusal> {
        self.check_class(owner, class, None)?;
        let identity = self.insert(owner, interface_epoch, Phase::Live(class), now_ms)?;
        Ok(self.grant(identity, class))
    }

    /// An app accepted a pending connection as `class` (durable or
    /// transient). On refusal the pending entry is unchanged: the caller
    /// aborts the PCB and calls `release`.
    pub fn accept(
        &mut self,
        identity: Identity,
        class: Class,
        now_ms: u32,
    ) -> Result<Grant, Refusal> {
        if !matches!(class, Class::Durable | Class::Transient) {
            return Err(Refusal::Invalid);
        }
        let (index, slot) = self.slot(identity)?;
        if slot.phase != Phase::Pending {
            return Err(Refusal::Invalid);
        }
        self.check_class(slot.owner, class, Some(Phase::Pending))?;
        self.set_phase(index, class, now_ms);
        Ok(self.grant(identity, class))
    }

    /// A transient peer became long-lived, for example after a WebSocket
    /// upgrade. Needs a free durable slot, otherwise the entry stays
    /// transient and the caller refuses the upgrade.
    pub fn promote(&mut self, identity: Identity, now_ms: u32) -> Result<Grant, Refusal> {
        let (index, slot) = self.slot(identity)?;
        if slot.phase != Phase::Live(Class::Transient) {
            return Err(Refusal::Invalid);
        }
        self.check_class(slot.owner, Class::Durable, Some(slot.phase))?;
        self.set_phase(index, Class::Durable, now_ms);
        Ok(self.grant(identity, Class::Durable))
    }

    fn set_phase(&mut self, index: usize, class: Class, now_ms: u32) {
        if let Some(Some(slot)) = self.slots.get_mut(index) {
            slot.phase = Phase::Live(class);
            slot.since = now_ms;
            slot.waiting = false;
        }
    }

    /// Reserve an index and record the entry. Nothing changes on failure.
    fn insert(
        &mut self,
        owner: Owner,
        interface_epoch: u32,
        phase: Phase,
        now_ms: u32,
    ) -> Result<Identity, Refusal> {
        let identity =
            self.handles
                .acquire(owner, interface_epoch)
                .map_err(|status| match status {
                    STATUS_STALE => Refusal::Stale,
                    _ => Refusal::NoIndex,
                })?;
        match self.slots.get_mut(usize::from(identity.index)) {
            Some(cell) => {
                *cell = Some(Slot {
                    identity,
                    owner,
                    phase,
                    since: now_ms,
                    waiting: false,
                    unacked: 0,
                });
                Ok(identity)
            }
            None => {
                // `new` checks the sizes, so this is not reachable. Undo.
                let _ = self.handles.release(identity);
                Err(Refusal::NoIndex)
            }
        }
    }

    fn grant(&self, identity: Identity, class: Class) -> Grant {
        Grant {
            identity,
            class,
            rx_limit: self.config.rx_limit(class),
            window: self.config.window(class),
            tx_unacked: match class {
                Class::Durable | Class::Transient => self.config.tx_unacked_peer,
                _ => 0,
            },
        }
    }

    /// Free an entry whose PCB is gone or was aborted, and give its
    /// reservation back. A repeated call is `Stale` and changes nothing.
    pub fn release(&mut self, identity: Identity) -> Result<(), Refusal> {
        let (index, _) = self.slot(identity)?;
        self.handles.release(identity).map_err(refusal)?;
        if let Some(cell) = self.slots.get_mut(index) {
            *cell = None;
        }
        Ok(())
    }

    /// End an entry whose PCB closes gracefully: free the entry and count the
    /// PCB as closing until `closed`. The result names the pot for `closed`.
    pub fn begin_close(&mut self, identity: Identity) -> Result<Closing, Refusal> {
        let (_, slot) = self.slot(identity)?;
        self.release(identity)?;
        if slot.phase == Phase::Live(Class::Legacy) {
            self.closing_legacy = self.closing_legacy.saturating_add(1);
            Ok(Closing::Legacy)
        } else {
            self.closing_other = self.closing_other.saturating_add(1);
            Ok(Closing::Other)
        }
    }

    /// lwIP freed a closing PCB. `Invalid` if none was closing in that pot.
    pub fn closed(&mut self, pot: Closing) -> Result<(), Refusal> {
        let count = match pot {
            Closing::Legacy => &mut self.closing_legacy,
            Closing::Other => &mut self.closing_other,
        };
        *count = count.checked_sub(1).ok_or(Refusal::Invalid)?;
        Ok(())
    }

    /// Free everything `owner` holds, for an instance that stopped. `visit`
    /// gets each identity once, in index order, so the caller can abort its
    /// PCB. Closing PCBs stay counted.
    pub fn release_owner(&mut self, owner: Owner, mut visit: impl FnMut(Identity)) {
        let slots = &mut self.slots;
        self.handles.release_owner(owner, |identity| {
            if let Some(cell) = slots.get_mut(usize::from(identity.index)) {
                *cell = None;
            }
            visit(identity);
        });
    }

    /// Free everything acquired under another interface epoch than `current`.
    /// Call it at every epoch change, before any admission with the new one.
    pub fn release_old_interface(&mut self, current: u32, mut visit: impl FnMut(Identity)) {
        let slots = &mut self.slots;
        self.handles.release_old_interface(current, |identity| {
            if let Some(cell) = slots.get_mut(usize::from(identity.index)) {
                *cell = None;
            }
            visit(identity);
        });
    }

    /// Start a new VM epoch with an empty table. The caller has aborted or
    /// closed every PCB and passes an epoch no identity still carries.
    pub fn reset(&mut self, vm_epoch: u32) -> Result<(), Refusal> {
        self.handles.reset(vm_epoch).map_err(refusal)?;
        self.slots = [None; N];
        self.closing_legacy = 0;
        self.closing_other = 0;
        Ok(())
    }

    fn slot_mut(&mut self, identity: Identity) -> Result<&mut Slot, Refusal> {
        let (index, _) = self.slot(identity)?;
        match self.slots.get_mut(index) {
            Some(Some(slot)) => Ok(slot),
            _ => Err(Refusal::Stale),
        }
    }

    /// The entry's peer made progress: bytes moved either way. Restarts its
    /// deadline.
    pub fn progress(&mut self, identity: Identity, now_ms: u32) -> Result<(), Refusal> {
        let slot = self.slot_mut(identity)?;
        slot.since = now_ms;
        Ok(())
    }

    /// Mark a durable peer as waiting for something from the peer or the app.
    /// Turning waiting on starts the deadline; turning it on again keeps the
    /// start. Pending and transient entries are always on a deadline.
    pub fn set_waiting(
        &mut self,
        identity: Identity,
        waiting: bool,
        now_ms: u32,
    ) -> Result<(), Refusal> {
        let slot = self.slot_mut(identity)?;
        if waiting && !slot.waiting {
            slot.since = now_ms;
        }
        slot.waiting = waiting;
        Ok(())
    }

    /// Entries past their deadline, once each, in index order.
    pub fn expired(&self, now_ms: u32, mut visit: impl FnMut(Identity, Expired)) {
        let cfg = &self.config;
        for slot in self.slots.iter().flatten() {
            let (limit, why) = match slot.phase {
                Phase::Pending => (cfg.pending_ms, Expired::Pending),
                Phase::Live(Class::Transient) => (cfg.transient_ms, Expired::Transient),
                Phase::Live(Class::Durable) if slot.waiting => {
                    (cfg.durable_stall_ms, Expired::Durable)
                }
                Phase::Live(_) => continue,
            };
            // Intervals are below 2^31 ms, so the signed difference is exact.
            if now_ms.wrapping_sub(slot.since) as i32 >= limit as i32 {
                visit(slot.identity, why);
            }
        }
    }

    /// Record the unacknowledged transmit bytes of a peer, as lwIP reports.
    pub fn set_unacked(&mut self, identity: Identity, bytes: u32) -> Result<(), Refusal> {
        let slot = self.slot_mut(identity)?;
        slot.unacked = bytes;
        Ok(())
    }

    /// How many of `want` bytes a peer may queue now: within its own cap and
    /// the total over all peers. Legacy and system entries are not limited
    /// here.
    pub fn tx_allow(&self, identity: Identity, want: u32) -> Result<u32, Refusal> {
        let (_, slot) = self.slot(identity)?;
        if !matches!(slot.phase, Phase::Live(Class::Durable | Class::Transient)) {
            return Ok(want);
        }
        let cfg = &self.config;
        let own = cfg.tx_unacked_peer.saturating_sub(slot.unacked);
        let all = cfg.tx_unacked_total.saturating_sub(self.unacked_total());
        Ok(want.min(own).min(all))
    }
}

fn refusal(status: Status) -> Refusal {
    match status {
        STATUS_STALE => Refusal::Stale,
        _ => Refusal::Invalid,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const EPOCH: u32 = 20;
    const A: Owner = Owner {
        vm_epoch: 7,
        slot: 1,
        generation: 3,
    };
    const B: Owner = Owner {
        vm_epoch: 7,
        slot: 2,
        generation: 1,
    };
    const WORKER: Owner = Owner {
        vm_epoch: 7,
        slot: 3,
        generation: 9,
    };
    const T: u32 = 1_000;

    fn table() -> Admission<10> {
        Admission::new(Config::TARGET, 7).unwrap()
    }

    /// Admit a pending connection and accept it as `class`.
    fn peer(adm: &mut Admission<10>, owner: Owner, class: Class) -> Result<Grant, Refusal> {
        let id = adm.admit_pending(owner, EPOCH, T)?;
        adm.accept(id, class, T)
    }

    /// Everything that must hold after every call, whatever the result.
    fn invariants<const N: usize>(adm: &Admission<N>) {
        let cfg = *adm.config();
        let physical = u32::from(adm.count_pending())
            + u32::from(adm.count_class(Class::Durable))
            + u32::from(adm.count_class(Class::Transient))
            + u32::from(adm.count_class(Class::Legacy))
            + u32::from(adm.count_class(Class::System))
            + u32::from(adm.closing());
        assert!(physical <= u32::from(cfg.pcbs), "PCBs in use {physical}");
        assert!(adm.count_pending() <= cfg.pending_max);
        assert!(adm.count_class(Class::Durable) <= cfg.durable_max);
        assert!(adm.count_class(Class::Transient) <= cfg.transient_max);
        assert!(adm.count_class(Class::Legacy) <= cfg.legacy_reserve);
        assert!(adm.count_class(Class::System) <= cfg.system_reserve);
        let usable = u32::from(cfg.pool_pbufs - cfg.pbuf_spare);
        assert!(adm.pbufs_charged() <= usable);
        for owner in [A, B, WORKER] {
            let (total, durable) = adm.owner_counts(owner);
            assert!(total <= cfg.owner_total_max && durable <= cfg.owner_durable_max);
        }
    }

    fn snapshot(adm: &Admission<10>) -> (u16, u16, u16, u16, u16, u16, u32, u32) {
        (
            adm.count_pending(),
            adm.count_class(Class::Durable),
            adm.count_class(Class::Transient),
            adm.count_class(Class::Legacy),
            adm.count_class(Class::System),
            adm.closing(),
            adm.pbufs_charged(),
            adm.committed(),
        )
    }

    // ---- configuration: host evidence against target budgets ----

    #[test]
    fn target_config_is_accepted_and_fills_the_pool_exactly() {
        let cfg = Config::TARGET;
        assert_eq!(cfg.check(), Ok(()));
        // 2 legacy x 9, 4 durable x 5, 1 transient x 3.
        assert_eq!(cfg.pbuf_demand(), 18 + 20 + 3);
        assert!(cfg.pbuf_demand() <= u32::from(cfg.pool_pbufs - cfg.pbuf_spare));
        // N55: 6,400 B was held in 9 pbufs.
        assert_eq!(cfg.pbufs(6400), 9);
        // 4 durable + 2 legacy + 1 transient + 2 pending + 1 closing.
        assert_eq!(4 + 2 + 1 + 2 + 1, u32::from(cfg.pcbs));
    }

    #[test]
    fn host_window_for_durable_peers_fails_the_pbuf_ceiling() {
        // N55 held 20,000 B for four stalled peers at the full window.
        let cfg = Config {
            durable_window: 6400,
            ..Config::TARGET
        };
        assert_eq!(cfg.pbuf_demand(), 18 + 36 + 3);
        assert_eq!(cfg.check(), Err(ConfigError::PbufCeiling));
        assert!(EVIDENCE_PEAK_POOL_PBUFS < cfg.pool_pbufs);
    }

    #[test]
    fn full_model_needs_the_tested_pool_segments_and_heap() {
        let cfg = Config::TARGET;
        let heap = |bytes| Config {
            lwip_heap_bytes: bytes,
            ..cfg
        };
        assert_eq!(
            heap(EVIDENCE_HEAP_FAILED_BYTES).check(),
            Err(ConfigError::HeapUnproven)
        );
        assert_eq!(
            heap(EVIDENCE_HEAP_BYTES - 1).check(),
            Err(ConfigError::HeapUnproven)
        );
        assert_eq!(heap(EVIDENCE_HEAP_BYTES).check(), Ok(()));
        let segs = Config {
            tcp_segs: 48,
            ..cfg
        };
        assert_eq!(segs.check(), Err(ConfigError::PoolUnproven));
        let pool = Config {
            pool_pbufs: EVIDENCE_POOL_PBUFS - 1,
            pbuf_spare: 0,
            ..cfg
        };
        assert_eq!(pool.check(), Err(ConfigError::PoolUnproven));
        // A smaller model is not covered by the full-model figures.
        let small = Config {
            durable_max: 2,
            owner_durable_max: 2,
            lwip_heap_bytes: 8000,
            ..cfg
        };
        assert_eq!(small.check(), Ok(()));
    }

    #[test]
    fn legacy_receive_limit_is_at_least_the_window() {
        let cfg = Config {
            legacy_rx_limit: 1024,
            ..Config::TARGET
        };
        assert_eq!(cfg.check(), Err(ConfigError::Window));
        let cfg = Config {
            transient_window: 6401,
            ..Config::TARGET
        };
        assert_eq!(cfg.check(), Err(ConfigError::Window));
    }

    #[test]
    fn bad_configurations_are_refused() {
        let t = Config::TARGET;
        assert_eq!(Config { pcbs: 0, ..t }.check(), Err(ConfigError::Zero));
        assert_eq!(Config { mss: 0, ..t }.check(), Err(ConfigError::Zero));
        assert_eq!(
            Config { pending_ms: 0, ..t }.check(),
            Err(ConfigError::Zero)
        );
        assert_eq!(
            Config {
                pending_ms: 1 << 31,
                ..t
            }
            .check(),
            Err(ConfigError::Zero)
        );
        assert_eq!(
            Config {
                pending_ms: (1 << 31) - 1,
                ..t
            }
            .check(),
            Ok(())
        );
        assert_eq!(
            Config { pcbs: 9, ..t }.check(),
            Err(ConfigError::Overcommit)
        );
        assert_eq!(
            Config {
                tx_unacked_total: 512,
                ..t
            }
            .check(),
            Err(ConfigError::Transmit)
        );
        assert!(matches!(
            Admission::<9>::new(t, 7),
            Err(ConfigError::TableSmall)
        ));
    }

    // ---- admission order and caps ----

    #[test]
    fn the_full_model_fits_exactly() {
        // 4 durable + 2 legacy + 1 transient + 2 pending + 1 closing.
        let mut adm = table();
        let mut durable = Vec::new();
        for owner in [A, A, B, B] {
            durable.push(peer(&mut adm, owner, Class::Durable).unwrap());
        }
        peer(&mut adm, WORKER, Class::Transient).unwrap();
        adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        // One durable peer leaves and its PCB closes; a new peer takes the slot.
        assert_eq!(adm.begin_close(durable[0].identity), Ok(Closing::Other));
        peer(&mut adm, A, Class::Durable).unwrap();
        adm.admit_pending(A, EPOCH, T).unwrap();
        adm.admit_pending(B, EPOCH, T).unwrap();
        assert_eq!(adm.committed(), 10);
        invariants(&adm);
        // Everything is taken: no class has room.
        assert_eq!(
            adm.admit_pending(WORKER, EPOCH, T),
            Err(Refusal::PendingFull)
        );
        assert_eq!(
            adm.admit(Class::Durable, WORKER, EPOCH, T),
            Err(Refusal::ClassFull(Class::Durable))
        );
        // A second closing PCB would not fit: the replacement is refused.
        assert_eq!(adm.begin_close(durable[1].identity), Ok(Closing::Other));
        assert_eq!(
            adm.admit(Class::Durable, WORKER, EPOCH, T),
            Err(Refusal::PoolFull)
        );
        invariants(&adm);
    }

    #[test]
    fn a_closing_legacy_pcb_keeps_its_reserved_place_until_it_is_freed() {
        let mut adm = table();
        let first = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        let pot = adm.begin_close(first.identity).unwrap();
        assert_eq!(pot, Closing::Legacy);
        // A new transfer starts while the old PCB closes: 3 PCBs, none taken
        // from normal clients' share beyond what is free.
        let third = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        assert_eq!(adm.committed(), 3 + 1);
        // Fill every normal slot: the pool is now full of 3 + 1 + 6.
        for owner in [A, A, B, B] {
            peer(&mut adm, owner, Class::Durable).unwrap();
        }
        peer(&mut adm, WORKER, Class::Transient).unwrap();
        adm.admit_pending(A, EPOCH, T).unwrap();
        assert_eq!(adm.admit_pending(B, EPOCH, T), Err(Refusal::PoolFull));
        invariants(&adm);
        // Once lwIP frees the PCB, the place is available again.
        adm.closed(pot).unwrap();
        adm.admit_pending(B, EPOCH, T).unwrap();
        assert!(adm.handles.check(third.identity).is_ok());
    }

    #[test]
    fn a_fifth_persistent_client_is_refused_the_same_way_every_time() {
        let mut adm = table();
        let held: Vec<_> = [A, A, B, B]
            .into_iter()
            .map(|owner| peer(&mut adm, owner, Class::Durable).unwrap())
            .collect();
        // The SYN is admitted: a pending connection is allowed. The accept is
        // what refuses the fifth durable peer.
        let before = snapshot(&adm);
        for _ in 0..3 {
            let pending = adm.admit_pending(WORKER, EPOCH, T).unwrap();
            assert_eq!(
                adm.accept(pending, Class::Durable, T),
                Err(Refusal::ClassFull(Class::Durable))
            );
            assert_eq!(Refusal::ClassFull(Class::Durable).status(), STATUS_NO_SPACE);
            adm.release(pending).unwrap();
            assert_eq!(snapshot(&adm), before);
        }
        // Nobody was evicted.
        for grant in &held {
            assert!(adm.handles.check(grant.identity).is_ok());
        }
        // Outbound durable peers follow the same cap.
        assert_eq!(
            adm.admit(Class::Durable, WORKER, EPOCH, T),
            Err(Refusal::ClassFull(Class::Durable))
        );
        invariants(&adm);
    }

    #[test]
    fn a_slot_freed_by_a_durable_peer_goes_to_the_next_one() {
        let mut adm = table();
        let held: Vec<_> = [A, A, B, B]
            .into_iter()
            .map(|owner| peer(&mut adm, owner, Class::Durable).unwrap())
            .collect();
        peer(&mut adm, WORKER, Class::Durable).unwrap_err();
        adm.release(held[2].identity).unwrap();
        peer(&mut adm, WORKER, Class::Durable).unwrap();
        peer(&mut adm, WORKER, Class::Durable).unwrap_err();
        invariants(&adm);
    }

    #[test]
    fn a_transient_slot_is_kept_at_four_durable_peers() {
        let mut adm = table();
        for owner in [A, A, B, B] {
            peer(&mut adm, owner, Class::Durable).unwrap();
        }
        let transient = peer(&mut adm, WORKER, Class::Transient).unwrap();
        assert_eq!(transient.class, Class::Transient);
        assert_eq!(
            peer(&mut adm, WORKER, Class::Transient),
            Err(Refusal::ClassFull(Class::Transient))
        );
        // Once the slot is free it is available again.
        adm.release(transient.identity).unwrap();
        peer(&mut adm, WORKER, Class::Transient).unwrap();
        // And a durable peer cannot take it while durable slots are free.
        let mut adm = table();
        peer(&mut adm, A, Class::Transient).unwrap();
        for owner in [A, A, B, B] {
            peer(&mut adm, owner, Class::Durable).unwrap();
        }
        invariants(&adm);
    }

    #[test]
    fn promotion_needs_a_durable_slot_and_keeps_the_transient_otherwise() {
        let mut adm = table();
        let transient = peer(&mut adm, WORKER, Class::Transient).unwrap();
        for owner in [A, A, B] {
            peer(&mut adm, owner, Class::Durable).unwrap();
        }
        let grant = adm.promote(transient.identity, T).unwrap();
        assert_eq!(grant.class, Class::Durable);
        assert_eq!(grant.rx_limit, 1024);
        assert_eq!(adm.count_class(Class::Transient), 0);
        // A fourth durable peer exists now, so the next transient cannot upgrade.
        let second = peer(&mut adm, WORKER, Class::Transient).unwrap();
        let before = snapshot(&adm);
        assert_eq!(
            adm.promote(second.identity, T),
            Err(Refusal::ClassFull(Class::Durable))
        );
        assert_eq!(snapshot(&adm), before);
        assert_eq!(adm.promote(grant.identity, T), Err(Refusal::Invalid));
        invariants(&adm);
    }

    #[test]
    fn pending_connections_are_capped_across_owners() {
        let mut adm = table();
        adm.admit_pending(A, EPOCH, T).unwrap();
        adm.admit_pending(B, EPOCH, T).unwrap();
        assert_eq!(
            adm.admit_pending(WORKER, EPOCH, T),
            Err(Refusal::PendingFull)
        );
        assert_eq!(Refusal::PendingFull.status(), STATUS_NO_SPACE);
        invariants(&adm);
    }

    #[test]
    fn owner_caps_apply_per_owner_not_per_listener() {
        let cfg = Config {
            owner_durable_max: 2,
            owner_total_max: 3,
            ..Config::TARGET
        };
        let mut adm = Admission::<10>::new(cfg, 7).unwrap();
        peer(&mut adm, A, Class::Durable).unwrap();
        peer(&mut adm, A, Class::Durable).unwrap();
        // The third durable peer of A is refused though two are free. Its
        // pending entry stays until the caller aborts the PCB.
        let pending = adm.admit_pending(A, EPOCH, T).unwrap();
        assert_eq!(
            adm.accept(pending, Class::Durable, T),
            Err(Refusal::OwnerFull)
        );
        adm.release(pending).unwrap();
        peer(&mut adm, B, Class::Durable).unwrap();
        // A may still use a transient slot: its total is 3 of 3.
        peer(&mut adm, A, Class::Transient).unwrap();
        assert_eq!(adm.admit_pending(A, EPOCH, T), Err(Refusal::OwnerFull));
        // Both refusals left no pending entry behind.
        assert_eq!(adm.count_pending(), 0);
        invariants(&adm);
    }

    #[test]
    fn legacy_and_system_use_cannot_be_taken_by_normal_clients() {
        let mut adm = table();
        for owner in [A, A, B, B] {
            peer(&mut adm, owner, Class::Durable).unwrap();
        }
        peer(&mut adm, WORKER, Class::Transient).unwrap();
        adm.admit_pending(A, EPOCH, T).unwrap();
        adm.admit_pending(B, EPOCH, T).unwrap();
        // Seven PCBs held by normal clients, three still reserved.
        assert_eq!(adm.committed(), 10);
        assert!(adm.admit(Class::Legacy, WORKER, EPOCH, T).is_ok());
        assert!(adm.admit(Class::Legacy, WORKER, EPOCH, T).is_ok());
        assert_eq!(
            adm.admit(Class::Legacy, WORKER, EPOCH, T),
            Err(Refusal::ClassFull(Class::Legacy))
        );
        assert!(adm.admit(Class::System, WORKER, EPOCH, T).is_ok());
        assert_eq!(
            adm.admit(Class::System, WORKER, EPOCH, T),
            Err(Refusal::ClassFull(Class::System))
        );
        invariants(&adm);
    }

    #[test]
    fn a_closing_flood_stops_normal_admission_but_not_the_legacy_reserve() {
        let mut adm = table();
        let ids: Vec<_> = (0..4)
            .map(|i| {
                peer(&mut adm, if i < 2 { A } else { B }, Class::Durable)
                    .unwrap()
                    .identity
            })
            .collect();
        for id in &ids[..3] {
            assert_eq!(adm.begin_close(*id), Ok(Closing::Other));
        }
        assert_eq!(adm.closing(), 3);
        // Three closing PCBs, one durable peer: 1 + 3 + 2 legacy = 6, so there
        // is room for the transient, durable and pending PCBs up to ten.
        for owner in [A, A, B] {
            peer(&mut adm, owner, Class::Durable).unwrap();
        }
        peer(&mut adm, WORKER, Class::Transient).unwrap();
        // 4 durable + 1 transient + 3 closing + 2 legacy = 10: no pending.
        assert_eq!(adm.admit_pending(A, EPOCH, T), Err(Refusal::PoolFull));
        // The legacy reserve is still there.
        adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        invariants(&adm);
    }

    #[test]
    fn closing_pcbs_are_counted_until_lwip_frees_them() {
        let mut adm = table();
        let grant = peer(&mut adm, A, Class::Durable).unwrap();
        let committed = adm.committed();
        let pot = adm.begin_close(grant.identity).unwrap();
        assert_eq!(adm.closing(), 1);
        // The entry is gone, so its identity is stale.
        assert_eq!(adm.begin_close(grant.identity), Err(Refusal::Stale));
        assert_eq!(adm.release(grant.identity), Err(Refusal::Stale));
        assert!(adm.committed() <= committed);
        adm.closed(pot).unwrap();
        assert_eq!(adm.closed(pot), Err(Refusal::Invalid));
        assert_eq!(adm.closed(Closing::Legacy), Err(Refusal::Invalid));
        assert_eq!(adm.closing(), 0);
    }

    // ---- rollback and release ----

    #[test]
    fn a_failed_allocation_rolls_back_to_the_exact_start() {
        let mut adm = table();
        peer(&mut adm, A, Class::Durable).unwrap();
        let before = snapshot(&adm);
        for class in [
            Class::Legacy,
            Class::System,
            Class::Durable,
            Class::Transient,
        ] {
            let grant = adm.admit(class, A, EPOCH, T).unwrap();
            assert_ne!(snapshot(&adm), before);
            // lwIP could not allocate the PCB: give the reservation back.
            adm.release(grant.identity).unwrap();
            assert_eq!(snapshot(&adm), before);
            assert_eq!(adm.release(grant.identity), Err(Refusal::Stale));
            assert_eq!(adm.set_unacked(grant.identity, 1), Err(Refusal::Stale));
        }
        let pending = adm.admit_pending(B, EPOCH, T).unwrap();
        adm.release(pending).unwrap();
        assert_eq!(snapshot(&adm), before);
        assert_eq!(adm.accept(pending, Class::Durable, T), Err(Refusal::Stale));
    }

    #[test]
    fn a_refusal_changes_nothing_and_uses_no_handle() {
        let mut adm = table();
        let held: Vec<_> = [A, A, B, B]
            .into_iter()
            .map(|owner| peer(&mut adm, owner, Class::Durable).unwrap())
            .collect();
        let transient = peer(&mut adm, WORKER, Class::Transient).unwrap();
        adm.admit_pending(A, EPOCH, T).unwrap();
        adm.admit_pending(B, EPOCH, T).unwrap();
        let before = snapshot(&adm);
        for _ in 0..10 {
            assert_eq!(
                adm.admit_pending(WORKER, EPOCH, T),
                Err(Refusal::PendingFull)
            );
            assert_eq!(
                adm.admit(Class::Durable, WORKER, EPOCH, T),
                Err(Refusal::ClassFull(Class::Durable))
            );
            assert_eq!(
                adm.admit(Class::Transient, WORKER, EPOCH, T),
                Err(Refusal::ClassFull(Class::Transient))
            );
            assert_eq!(
                adm.promote(transient.identity, T),
                Err(Refusal::ClassFull(Class::Durable))
            );
            assert_eq!(snapshot(&adm), before);
        }
        // Refusals took no index and no sequence: the freed index is used
        // for the second time only.
        adm.release(held[0].identity).unwrap();
        let next = adm.admit_pending(WORKER, EPOCH, T);
        assert_eq!(next, Err(Refusal::PendingFull));
        let pending = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap().identity;
        assert_eq!((pending.index, pending.sequence), (0, 2));
    }

    #[test]
    fn wrong_phase_and_class_requests_are_invalid() {
        let mut adm = table();
        let live = peer(&mut adm, A, Class::Durable).unwrap();
        let pending = adm.admit_pending(A, EPOCH, T).unwrap();
        assert_eq!(
            adm.accept(live.identity, Class::Durable, T),
            Err(Refusal::Invalid)
        );
        assert_eq!(adm.accept(pending, Class::Legacy, T), Err(Refusal::Invalid));
        assert_eq!(adm.accept(pending, Class::System, T), Err(Refusal::Invalid));
        assert_eq!(adm.promote(pending, T), Err(Refusal::Invalid));
        let mut forged = live.identity;
        forged.reserved = 1;
        assert_eq!(adm.release(forged), Err(Refusal::Invalid));
        forged.reserved = 0;
        forged.sequence += 1;
        assert_eq!(adm.release(forged), Err(Refusal::Stale));
        assert_eq!(Refusal::Invalid.status(), STATUS_INVALID);
        assert_eq!(Refusal::Stale.status(), STATUS_STALE);
        assert_eq!(Refusal::PoolFull.status(), STATUS_NO_SPACE);
        assert_eq!(Refusal::OwnerFull.status(), STATUS_NO_SPACE);
        assert_eq!(Refusal::NoIndex.status(), STATUS_NO_SPACE);
    }

    // ---- generation and epoch changes ----

    #[test]
    fn a_stopped_instance_loses_everything_and_a_new_generation_starts_fresh() {
        let mut adm = table();
        let old = peer(&mut adm, A, Class::Durable).unwrap();
        let pending = adm.admit_pending(A, EPOCH, T).unwrap();
        let other = peer(&mut adm, B, Class::Durable).unwrap();
        let closing = peer(&mut adm, A, Class::Durable).unwrap();
        adm.begin_close(closing.identity).unwrap();
        let mut seen = Vec::new();
        adm.release_owner(A, |identity| seen.push(identity));
        assert_eq!(seen, vec![old.identity, pending]);
        assert_eq!(adm.accept(pending, Class::Durable, T), Err(Refusal::Stale));
        assert_eq!(adm.release(old.identity), Err(Refusal::Stale));
        assert!(adm.handles.check(other.identity).is_ok());
        // The closing PCB stays counted until lwIP frees it.
        assert_eq!(adm.closing(), 1);
        // The next generation of the slot is another owner with its own caps.
        let next = Owner { generation: 4, ..A };
        let grant = peer(&mut adm, next, Class::Durable).unwrap();
        assert_ne!(grant.identity, old.identity);
        assert_eq!(adm.release(old.identity), Err(Refusal::Stale));
        invariants(&adm);
    }

    #[test]
    fn a_new_interface_epoch_ends_old_entries_before_new_ones_are_admitted() {
        let mut adm = table();
        let old = peer(&mut adm, A, Class::Durable).unwrap();
        let legacy = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        let mut seen = Vec::new();
        adm.release_old_interface(EPOCH + 1, |identity| seen.push(identity));
        assert_eq!(seen, vec![old.identity, legacy.identity]);
        assert_eq!(adm.count_class(Class::Durable), 0);
        assert_eq!(adm.count_class(Class::Legacy), 0);
        assert_eq!(adm.pbufs_charged(), 0);
        assert_eq!(adm.release(old.identity), Err(Refusal::Stale));
        // Entries of the new epoch survive a repeated call with it.
        let fresh = adm.admit_pending(A, EPOCH + 1, T).unwrap();
        assert_eq!(fresh.interface_epoch, EPOCH + 1);
        adm.release_old_interface(EPOCH + 1, |_| panic!("nothing is old"));
        assert!(adm.accept(fresh, Class::Durable, T).is_ok());
    }

    #[test]
    fn vm_reset_clears_the_table_and_refuses_the_old_epoch() {
        let mut adm = table();
        let old = peer(&mut adm, A, Class::Durable).unwrap();
        let closing = peer(&mut adm, B, Class::Durable).unwrap();
        adm.begin_close(closing.identity).unwrap();
        assert_eq!(adm.reset(7), Err(Refusal::Invalid));
        assert_eq!(adm.count_class(Class::Durable), 1);
        adm.reset(8).unwrap();
        assert_eq!(snapshot(&adm).0, 0);
        assert_eq!(adm.count_class(Class::Durable), 0);
        assert_eq!(adm.closing(), 0);
        assert_eq!(adm.release(old.identity), Err(Refusal::Stale));
        // An owner of the old VM is refused, and nothing is reserved.
        assert_eq!(adm.admit_pending(A, EPOCH, T), Err(Refusal::Stale));
        assert_eq!(adm.count_pending(), 0);
        let fresh = Owner { vm_epoch: 8, ..A };
        assert!(adm.admit_pending(fresh, EPOCH, T).is_ok());
    }

    // ---- slow peers ----

    fn expired_ids(adm: &Admission<10>, now: u32) -> Vec<(Identity, Expired)> {
        let mut out = Vec::new();
        adm.expired(now, |identity, why| out.push((identity, why)));
        out
    }

    #[test]
    fn a_pending_connection_expires_at_its_deadline() {
        let mut adm = table();
        let id = adm.admit_pending(A, EPOCH, T).unwrap();
        assert!(expired_ids(&adm, T + 4_999).is_empty());
        assert_eq!(expired_ids(&adm, T + 5_000), vec![(id, Expired::Pending)]);
        // Ending it frees the place at once.
        adm.release(id).unwrap();
        assert!(expired_ids(&adm, T + 9_999).is_empty());
        assert!(adm.admit_pending(B, EPOCH, T + 9_999).is_ok());
    }

    #[test]
    fn a_transient_connection_restarts_its_deadline_on_progress() {
        let mut adm = table();
        let grant = peer(&mut adm, A, Class::Transient).unwrap();
        adm.progress(grant.identity, T + 4_000).unwrap();
        assert!(expired_ids(&adm, T + 8_999).is_empty());
        assert_eq!(
            expired_ids(&adm, T + 9_000),
            vec![(grant.identity, Expired::Transient)]
        );
        adm.release(grant.identity).unwrap();
        // The transient slot is free for the next request.
        peer(&mut adm, A, Class::Transient).unwrap();
    }

    #[test]
    fn a_durable_peer_is_on_a_deadline_only_while_waiting() {
        let mut adm = table();
        let grant = peer(&mut adm, A, Class::Durable).unwrap();
        // An idle durable peer may stay for any time.
        assert!(expired_ids(&adm, T + 1_000_000).is_empty());
        adm.set_waiting(grant.identity, true, T + 100).unwrap();
        // Waiting again does not extend the start.
        adm.set_waiting(grant.identity, true, T + 10_000).unwrap();
        assert!(expired_ids(&adm, T + 15_099).is_empty());
        assert_eq!(
            expired_ids(&adm, T + 15_100),
            vec![(grant.identity, Expired::Durable)]
        );
        adm.progress(grant.identity, T + 15_100).unwrap();
        assert!(expired_ids(&adm, T + 15_101).is_empty());
        adm.set_waiting(grant.identity, false, T + 20_000).unwrap();
        assert!(expired_ids(&adm, T + 100_000).is_empty());
    }

    #[test]
    fn deadlines_survive_the_clock_wrapping() {
        let mut adm = table();
        let start = u32::MAX - 1_000;
        let id = adm.admit_pending(A, EPOCH, start).unwrap();
        assert!(expired_ids(&adm, start.wrapping_add(4_999)).is_empty());
        assert_eq!(expired_ids(&adm, start.wrapping_add(5_000)).len(), 1);
        assert_eq!(expired_ids(&adm, start.wrapping_add(5_000))[0].0, id);
    }

    #[test]
    fn legacy_and_system_entries_have_no_deadline_here() {
        let mut adm = table();
        adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        adm.admit(Class::System, WORKER, EPOCH, T).unwrap();
        assert!(expired_ids(&adm, T + 1_000_000).is_empty());
    }

    #[test]
    fn expiry_is_reported_once_per_entry_in_index_order() {
        let mut adm = table();
        let a = adm.admit_pending(A, EPOCH, T).unwrap();
        let b = adm.admit_pending(B, EPOCH, T).unwrap();
        let ids = expired_ids(&adm, T + 6_000);
        assert_eq!(ids, vec![(a, Expired::Pending), (b, Expired::Pending)]);
    }

    #[test]
    fn unacknowledged_transmit_bytes_are_bounded_per_peer_and_in_total() {
        let mut adm = table();
        let durable: Vec<_> = [A, A, B, B]
            .into_iter()
            .map(|owner| peer(&mut adm, owner, Class::Durable).unwrap())
            .collect();
        let transient = peer(&mut adm, WORKER, Class::Transient).unwrap();
        let legacy = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        assert_eq!(durable[0].tx_unacked, 1024);
        assert_eq!(adm.tx_allow(durable[0].identity, 6144), Ok(1024));
        adm.set_unacked(durable[0].identity, 1000).unwrap();
        assert_eq!(adm.tx_allow(durable[0].identity, 100), Ok(24));
        adm.set_unacked(durable[0].identity, 1024).unwrap();
        assert_eq!(adm.tx_allow(durable[0].identity, 1), Ok(0));
        // Four peers that never ACK use 4,096 B, and the transient peer gets
        // nothing more: the heap of a healthy peer is protected.
        for grant in &durable[1..] {
            adm.set_unacked(grant.identity, 1024).unwrap();
        }
        assert_eq!(adm.unacked_total(), 4096);
        assert_eq!(adm.tx_allow(transient.identity, 512), Ok(0));
        assert_eq!(legacy.tx_unacked, 0);
        assert_eq!(adm.tx_allow(legacy.identity, 6144), Ok(6144));
        // An ACK frees room for others.
        adm.set_unacked(durable[3].identity, 0).unwrap();
        assert_eq!(adm.tx_allow(transient.identity, 4096), Ok(1024));
        invariants(&adm);
    }

    #[test]
    fn grants_carry_the_limits_of_the_class() {
        let mut adm = table();
        let durable = peer(&mut adm, A, Class::Durable).unwrap();
        let transient = peer(&mut adm, B, Class::Transient).unwrap();
        let legacy = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        // Legacy streams keep the whole window: 1,024 B ended N55 transfers
        // with code 9 when the reader stalled.
        assert_eq!((legacy.rx_limit, legacy.window), (6400, 6400));
        assert_eq!((durable.rx_limit, durable.window), (1024, 3200));
        assert_eq!((transient.rx_limit, transient.window), (1024, 1600));
    }

    // ---- a long deterministic walk ----

    #[test]
    fn invariants_hold_over_a_long_random_walk() {
        let mut adm = table();
        let owners = [A, B, WORKER];
        let mut live: Vec<Identity> = Vec::new();
        let mut closing: Vec<Closing> = Vec::new();
        let mut state = 0x2545_f491_u32;
        let mut next = || {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            state
        };
        let (mut admitted, mut refused) = (0u32, 0u32);
        for step in 0..30_000u32 {
            let owner = owners[(next() % 3) as usize];
            let now = T.wrapping_add(step * 37);
            let pick = (next() % 14) as usize;
            let result = match pick {
                0 | 1 | 2 => adm.admit_pending(owner, EPOCH, now).map(|id| live.push(id)),
                3 | 4 => match live.last().copied() {
                    Some(id) => {
                        let class = if next() % 3 == 0 {
                            Class::Transient
                        } else {
                            Class::Durable
                        };
                        adm.accept(id, class, now).map(|_| ())
                    }
                    None => Ok(()),
                },
                5 => {
                    let class = [
                        Class::Legacy,
                        Class::System,
                        Class::Durable,
                        Class::Transient,
                    ][(next() % 4) as usize];
                    adm.admit(class, owner, EPOCH, now)
                        .map(|g| live.push(g.identity))
                }
                6 | 7 if !live.is_empty() => {
                    let id = live.swap_remove(next() as usize % live.len());
                    adm.release(id)
                }
                8 if !live.is_empty() => {
                    let id = live.swap_remove(next() as usize % live.len());
                    adm.begin_close(id).map(|pot| closing.push(pot))
                }
                9 if !closing.is_empty() => {
                    let pot = closing.swap_remove(next() as usize % closing.len());
                    adm.closed(pot)
                }
                10 if !live.is_empty() => {
                    let id = live[next() as usize % live.len()];
                    adm.promote(id, now).map(|_| ())
                }
                11 if !live.is_empty() => {
                    let id = live[next() as usize % live.len()];
                    adm.set_unacked(id, next() % 2048)
                }
                12 if next() % 50 == 0 => {
                    adm.release_owner(owner, |_| {});
                    Ok(())
                }
                _ => Ok(()),
            };
            match result {
                Ok(()) => admitted += 1,
                Err(_) => refused += 1,
            }
            invariants(&adm);
        }
        assert!(admitted > 1_000 && refused > 1_000, "{admitted} {refused}");
    }
}
