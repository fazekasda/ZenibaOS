// SPDX-License-Identifier: Apache-2.0
//! TCP admission: which connections the service accepts, and how much each
//! may hold, so that legacy transfers and system use always find capacity and
//! slow or surplus peers are refused or ended in a predictable way.
//!
//! See "Capacity and release criteria" in `docs/network-design.md` and the
//! N55 results in `experiment/netnative/pools/README.md`.
//!
//! **Status: not enabled.** This module is the accounting. Nothing here
//! changes lwIP. `Config::TARGET` is refused by `Config::check` until the
//! integration evidence listed under "Before enabling TARGET" exists and the
//! flag `integration` is set by the change that provides it.
//!
//! # Classes and the PCB pool
//!
//! Every TCP control block (PCB) the service may use is counted here, by
//! class:
//!
//! - **Pending**: a PCB lwIP allocated for a SYN that no app has accepted,
//!   half-open or established and queued by N54. One total for all
//!   listeners.
//! - **Durable**: an accepted or outbound app peer that may live long. At most
//!   `durable_max` in total (four), also across listeners, and
//!   `owner_durable_max` per owner.
//! - **Transient**: a short HTTP or probe connection. It has its own slot, so
//!   it still fits when four durable peers exist. A durable peer never uses
//!   it, and a transient peer never uses a durable slot. `promote` turns a
//!   transient peer into a durable one only if a durable slot is free.
//! - **Legacy**: a V1 HTTPS transfer, an outbound PCB. `legacy_reserve` PCBs
//!   are kept for it.
//! - **System**: the service's own use. `system_reserve` PCBs are kept for it.
//! - **Closing**: a PCB that is shutting down but still holds lwIP storage.
//!   It is not an entry. A closing legacy PCB keeps its place in the legacy
//!   reserve. Any other closing PCB is counted with system use, so the system
//!   reserve is where the model's one closing PCB fits.
//!
//! A new entry is admitted only if the PCBs it commits fit: the pending,
//! durable and transient entries, plus the larger of the legacy entries (with
//! their closing PCBs) and the legacy reserve, plus the larger of the system
//! entries (with the other closing PCBs) and the system reserve, stay within
//! `pcbs`. So normal clients cannot reach reserved PCBs.
//!
//! Refusal never evicts a live peer. A refused accept leaves the pending entry
//! untouched; the caller aborts that PCB and calls `release`. The refusal
//! order is fixed and listed on [`Refusal`], so the same load gives the same
//! answer.
//!
//! # Closing PCBs and recycling
//!
//! `begin_close` counts the PCB as closing until `closed`. lwIP does not tell
//! the service when it frees a PCB in TIME_WAIT, so a count kept only by
//! `begin_close` and `closed` drifts upward. In the pinned lwIP (2.2.1)
//! `tcp_alloc`, when `memp_malloc` fails, first sends pending FINs, then calls
//! `tcp_kill_timewait` (the oldest TIME_WAIT PCB, `tcp_abort`, no callback),
//! then `tcp_kill_state` for LAST_ACK and then CLOSING (`tcp_abandon` without
//! RST), and only then `tcp_kill_prio`, which kills a PCB of strictly lower
//! priority. FIN_WAIT_1 and FIN_WAIT_2 are never recycled. TIME_WAIT leaves
//! on its own after 2 * `TCP_MSL`.
//!
//! So only closing PCBs that lwIP does not recycle may consume reserved
//! capacity. Core 0 counts them per pot and calls `reconcile` before
//! admissions, from the same timer that drives the lwIP slow timer, and in
//! the lifecycle paths below.
//!
//! - **Pots.** A closing legacy PCB holds a legacy place and any other closing
//!   PCB a system place, so the census is per pot (`Census::legacy`,
//!   `Census::other`). A single total cannot tell which reserve a surviving
//!   PCB belongs to: with two live legacy transfers, one closing legacy PCB
//!   and one closing durable PCB, the durable one may retire to TIME_WAIT
//!   first, and a total of one would charge it to the wrong reserve. The
//!   binding keeps a small table of its closing PCBs on core 0, each with its
//!   pot and its four-tuple, written when it calls `begin_close`. The census
//!   scans lwIP's lists and counts a PCB only if a table row matches it, so a
//!   reused PCB address is not mistaken for the old one. A closing PCB with no
//!   row counts as other.
//! - **Held.** A PCB counts as held if it is in FIN_WAIT_1 or FIN_WAIT_2, or if
//!   `tcp_close` could not send its FIN and set `TF_CLOSEPEND`: such a PCB is
//!   still ESTABLISHED or CLOSE_WAIT in the active list, owned by no entry,
//!   and `tcp_alloc` only retries its FIN (`tcp_handle_closepend`), it does
//!   not free it. It becomes recyclable only once the FIN went out (LAST_ACK
//!   or FIN_WAIT).
//! - **Recyclable.** TIME_WAIT, LAST_ACK and CLOSING PCBs. They are reported
//!   by `recyclable` only: a new allocation reclaims them.
//! - **Both directions.** The census sets each pot exactly, so a PCB lwIP
//!   holds that this table did not see is counted too, and a PCB lwIP freed
//!   silently stops counting.
//! - **Ordering.** The census and every `closed` call run on core 0 under the
//!   lwIP lock, so they never interleave. Process every callback that shows a
//!   PCB gone, and remove its row, before the pass that takes the census, and
//!   take the census and call `reconcile` in the same critical section. After
//!   a census, do not call `closed` for a PCB that census already left out:
//!   the count would drop twice. A callback that frees a counted PCB after
//!   the census may call `closed` once. The census is the authority, `closed`
//!   only keeps the count current between censuses. TIME_WAIT frees give no
//!   callback at all, which is why the census exists.
//!
//! # Memory held per peer
//!
//! lwIP gives each received segment its own `PBUF_POOL` pbuf. In the pinned
//! tree `PBUF_POOL_BUFSIZE` holds one full segment, so a segment of one byte
//! pins a whole pbuf. A byte or window figure cannot bound pbufs. The bound
//! is a count of pbufs, which this module charges per class:
//!
//! - **Receive table**: `*_table_pbufs`, the pbuf limit of the stream in the
//!   N31 table. The table has one limit for all streams today, so the binding
//!   needs a per-stream limit (integration item 4). It must be at least
//!   `ceil(rx_limit / mss)`, or the byte limit cannot be reached.
//! - **First chain**: a chain offered to an empty entry is always kept, so a
//!   stream holds `max(table limit, longest chain)` pbufs.
//! - **Refused and out-of-order data**: lwIP keeps one `refused_data` chain
//!   per PCB outside the table's count (`tcp_input` drops further data while
//!   it is held). That chain is the in-order segment (one pbuf) plus out-of-order
//!   segments that became contiguous. With `TCP_OOSEQ_PBUFS_LIMIT(pcb)` set
//!   to `L`, the chain and the rest of the out-of-order queue together stay at
//!   `1 + L` pbufs. The limit is a per-PCB macro in the pinned `opt.h`, so
//!   legacy PCBs and guest PCBs can differ (`ooseq_legacy`, `ooseq_guest`).
//!   Without the macro the out-of-order queue is unbounded and tiny segments
//!   can take the whole pool.
//! - **Pending PCBs** hold only a refused chain, `1 + ooseq_guest`, until
//!   accepted.
//!
//! `charge` = `max(table limit, 1 + L) + 1 + L` for an accepted class and
//! `Config::pbuf_demand` adds all classes at their caps. `Config::check`
//! requires the demand to fit the pool minus `pbuf_spare`. Nothing is charged
//! for bytes in flight inside the `TCP_SND_BUF` or the segment pool; those are
//! the segment and heap figures below. N55 held 6,400 B in 9 pbufs, which this
//! formula gives for one legacy stream with `L = 0` (8 in the table, 1
//! refused). That is one host result, not a ceiling check: the N55 peers were
//! well behaved.
//!
//! Legacy streams keep a receive limit of at least `tcp_wnd`. A smaller one
//! made a stalled transfer end with code 9 in N55.
//!
//! Unacknowledged transmit bytes are capped per peer and in total
//! (`tx_allow`). A peer that never ACKs otherwise holds heap blocks until a
//! healthy peer starves.
//!
//! # The pinned lwIP contract
//!
//! These are properties of the lwIP in `reference/tufty2350/sources.nix`
//! (2.2.1, `src/core`), read from the source, not measured.
//!
//! - **Window before accept.** `tcp_alloc` gives every PCB `rcv_wnd` and
//!   `rcv_ann_wnd` of `TCP_WND`. `tcp_listen_input` allocates, then sends the
//!   SYN|ACK with that window. There is no per-listener or per-PCB window
//!   before the SYN|ACK without a patch. A peer may therefore send up to
//!   `TCP_WND` bytes in its first flight.
//! - **First flight.** The accept callback runs in `tcp_process` when the
//!   handshake ACK arrives, before `tcp_receive` handles any data in that
//!   segment. A handler may lower `rcv_wnd` there. `tcp_receive` then trims or
//!   drops what lies beyond it and the peer retransmits. Later segments
//!   already arrive under the lowered window. N54's accept callback is that
//!   point, so a PCB leaves it at `pending_window` without a patch. An
//!   accept as durable or transient lowers `rcv_wnd` by `Config::window_cut`
//!   once more; it never raises it.
//! - **Announced edge.** `tcp_update_rcv_ann_wnd` never moves the announced
//!   right edge back, so a lowered `rcv_wnd` does not shrink what the peer may
//!   still send. The excess is dropped, not queued. A patch that sets
//!   `rcv_wnd` and `rcv_ann_wnd` in `tcp_listen_input` before the SYN|ACK
//!   would make the advertised window honest. It is optional here.
//! - **Credit.** `tcp_recved` adds the consumed bytes to `rcv_wnd`, up to
//!   `TCP_WND_MAX`. Return credit only for bytes read, as N31 does, and the
//!   window stays at the lowered figure. A zero-length FIN adjusts `rcv_wnd`
//!   by one.
//! - **Graceful close or reset.** `tcp_close` sends a RST, not a FIN, when
//!   `refused_data` is held or `rcv_wnd != TCP_WND_MAX(pcb)`. A lowered window
//!   therefore turns every close into a RST. Before a graceful close, with
//!   all received bytes read, the binding sets `rcv_wnd` back to `TCP_WND`
//!   (the field is public). With unread bytes the RST is the right answer.
//! - **Pending admission.** Before `tcp_alloc`, `tcp_listen_input` checks only
//!   the listener's backlog. There is no hook. Three ways, strongest last:
//!   (1) set each listener's backlog so the sum is at most `pending_max`: the
//!   pending cap holds before allocation, with no patch, but owner and
//!   reserve checks run only at the accept callback, where a refusal aborts
//!   the PCB with a RST; (2) enable `LWIP_TCP_PCB_NUM_EXT_ARGS` and refuse in
//!   the passive-open callback, which runs after allocation and before the
//!   SYN|ACK and abandons the PCB without a RST (the peer retransmits); (3) a
//!   narrow experiment-only patch that calls `admit_pending` before
//!   `tcp_alloc`, so a refused SYN allocates nothing and cannot recycle a
//!   TIME_WAIT PCB.
//! - **Eviction.** `tcp_kill_prio` kills only PCBs of strictly lower
//!   priority. All service PCBs and listeners use the default priority.
//!
//! # Before enabling TARGET
//!
//! `Config::TARGET` stays refused (`ConfigError::NoIntegrationEvidence`) until
//! one change provides all of the following, on the pinned lwIP, with the
//! N55 full model, and records the figures:
//!
//! 1. A window of `pending_window` set in the N54 accept callback, and the
//!    first flight of `TCP_WND` bytes against it, with the pool peak.
//! 2. The accept-time cut to the durable and transient windows.
//! 3. Graceful close after a drained stream gives a FIN, and a close with
//!    unread bytes gives a RST.
//! 4. A per-stream limit of bytes and pbufs in the N31 table.
//! 5. `TCP_OOSEQ_PBUFS_LIMIT(pcb)` per PCB, tested with one-byte in-order and
//!    out-of-order segments against each class: pool peak at most the
//!    demand.
//! 6. One of the pending admission routes, with a fifth durable client, four
//!    stalled readers and a SYN burst.
//! 7. `reconcile` fed by a census of `tcp_tw_pcbs` and the active list through
//!    100 close cycles with per-pot rows (legacy and other, four-tuple
//!    checked), TF_CLOSEPEND PCBs counted as held, and the interface and VM
//!    reset paths.
//! 8. The measured heap and segment peaks, replacing the host figures here.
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
//! synthetic stack on the pinned lwIP core, no hardware, host heap layout.
//! They are tested sufficient points, not minima. [`Config::TARGET`] holds
//! target budgets. Its PCB, pool, segment and heap figures are the tested
//! ones. The windows, the pbuf limits, the out-of-order limits, the transmit
//! caps and the deadlines are not host results.
//!
//! # Caller duties
//!
//! - **Serialization.** The table has no lock. Core 0 owns it, as for
//!   [`Handles`], or the caller serializes every call.
//! - **Owner.** `Owner` comes from the runtime, never from a guest argument.
//!   Classes `Legacy` and `System` come from the binding, never from a guest.
//! - **Before allocating.** Call `admit_pending` or `admit` before lwIP
//!   allocates a PCB where the route above allows it, and `release` the entry
//!   if the allocation then fails. The entry is the reservation: nothing else
//!   is rolled back.
//! - **Owner stop and interface change.** `release_owner` and
//!   `release_old_interface` free entries and visit them. The caller aborts
//!   each visited PCB (no closing PCB remains) and calls `reconcile`. To close
//!   one gracefully, call `begin_close` before.
//! - **VM reset.** `reset` takes the census taken after every PCB was aborted
//!   or closed, with an epoch no identity still carries. PCBs that are still
//!   closing stay counted.
//! - **Closing.** `begin_close` frees the entry and counts the PCB as closing,
//!   and returns the pot to pass to `closed` when the err or close callback
//!   shows the PCB gone. `reconcile` covers the PCBs lwIP frees silently.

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
    /// The integration evidence for this configuration is not recorded.
    NoIntegrationEvidence,
    /// A count, size or interval that must not be zero is zero, or an
    /// interval is 2^31 ms or more.
    Zero,
    /// The table has fewer indices than `pcbs`.
    TableSmall,
    /// The reserves and class caps together need more than `pcbs`.
    Overcommit,
    /// A window is out of order (`durable` or `transient` above `pending`,
    /// `pending` above `tcp_wnd`), is below one segment, or the legacy limit
    /// is below `tcp_wnd`.
    Window,
    /// A table pbuf limit is below the pbufs its byte limit needs.
    TablePbufs,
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
/// For one request the first matching cause is reported, in the order
/// `Stale`, `Invalid`, then the class cap (`ClassFull`, or `PendingFull` for a
/// SYN), `OwnerFull`, `PoolFull`, `NoIndex`.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Refusal {
    /// The owner is from another VM epoch, or the identity is not live.
    Stale,
    /// The identity is invalid, or the entry is not in the phase the call
    /// needs.
    Invalid,
    /// The class cap is reached: durable, transient, legacy or system. For a
    /// fifth durable peer this is the answer.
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

/// The closing PCBs lwIP holds, counted by the caller on core 0 from
/// `tcp_active_pcbs` and `tcp_tw_pcbs`, for PCBs no entry owns. See "Closing
/// PCBs and recycling" for what counts as held and the ordering rules.
#[derive(Copy, Clone, Debug, Default, Eq, PartialEq)]
pub struct Census {
    /// Held closing PCBs that were legacy transfers: they keep a place in the
    /// legacy reserve.
    pub legacy: u16,
    /// Held closing PCBs of any other class, and closing PCBs with no row in
    /// the binding's table: counted with system use.
    pub other: u16,
    /// Closing PCBs a new allocation reclaims (TIME_WAIT, LAST_ACK,
    /// CLOSING), of any pot.
    pub recyclable: u16,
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
    /// `TCP_WND`: what a PCB has until a handler lowers it.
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
    /// Receive limit of a transient stream.
    pub transient_rx_limit: u32,
    /// Window of a PCB from the N54 accept callback until it is accepted.
    pub pending_window: u32,
    /// Window of a durable PCB. At most `pending_window`.
    pub durable_window: u32,
    /// Window of a transient PCB. At most `pending_window`.
    pub transient_window: u32,
    /// Receive table pbuf limit of a legacy stream.
    pub legacy_table_pbufs: u16,
    /// Receive table pbuf limit of a durable stream.
    pub durable_table_pbufs: u16,
    /// Receive table pbuf limit of a transient stream.
    pub transient_table_pbufs: u16,
    /// `TCP_OOSEQ_PBUFS_LIMIT` of a legacy PCB.
    pub ooseq_legacy: u16,
    /// `TCP_OOSEQ_PBUFS_LIMIT` of every other PCB.
    pub ooseq_guest: u16,
    /// Pbufs one system PCB may hold. Zero while no system user receives
    /// data on TCP: DHCP, DNS, mDNS and SNTP use UDP, the legacy TLS
    /// clients are legacy PCBs, and a closing PCB frees its queued data in
    /// `tcp_pcb_purge`.
    pub system_pbufs: u16,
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
    /// The integration evidence for this configuration is recorded.
    pub integration: bool,
}

impl Config {
    /// Target budget. Not enabled: `integration` is false, so `check` refuses
    /// it until the items under "Before enabling TARGET" are met.
    ///
    /// PCBs, pool, segments and heap are the N55 figures that passed on the
    /// host. The model is 4 durable, 2 legacy, 1 transient, 2 pending and 1
    /// closing, which is exactly 10. Everything else is a target, not a host
    /// result: 1,600 B windows (two segments), a 1 KiB receive limit for
    /// guest streams, per-stream table limits of 8 (legacy), 3 and 2 pbufs,
    /// an out-of-order limit of 2 pbufs for legacy PCBs and none for guest
    /// PCBs, a 1 KiB transmit cap per peer and the 5 s and 15 s deadlines of
    /// the design's starting budgets. Demand is 43 pbufs of the 44 usable.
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
        pbuf_spare: 4,
        tcp_segs: EVIDENCE_TCP_SEGS,
        lwip_heap_bytes: EVIDENCE_HEAP_BYTES,
        legacy_rx_limit: 6400,
        durable_rx_limit: 1024,
        transient_rx_limit: 1024,
        pending_window: 1600,
        durable_window: 1600,
        transient_window: 1600,
        legacy_table_pbufs: 8,
        durable_table_pbufs: 3,
        transient_table_pbufs: 2,
        ooseq_legacy: 2,
        ooseq_guest: 0,
        system_pbufs: 0,
        tx_unacked_peer: 1024,
        tx_unacked_total: 4096,
        pending_ms: 5_000,
        transient_ms: 5_000,
        durable_stall_ms: 15_000,
        integration: false,
    };

    /// Pbufs a class may hold at its ceiling (see "Memory held per peer").
    fn charge(&self, class: Class) -> u32 {
        let of = |table: u16, ooseq: u16| {
            let chain = 1 + u32::from(ooseq);
            u32::from(table).max(chain) + chain
        };
        match class {
            Class::Legacy => of(self.legacy_table_pbufs, self.ooseq_legacy),
            Class::Durable => of(self.durable_table_pbufs, self.ooseq_guest),
            Class::Transient => of(self.transient_table_pbufs, self.ooseq_guest),
            Class::System => u32::from(self.system_pbufs),
        }
    }

    /// Pbufs a pending PCB may hold: its refused chain.
    fn pending_charge(&self) -> u32 {
        1 + u32::from(self.ooseq_guest)
    }

    /// Pool pbufs charged when every class is at its cap.
    pub fn pbuf_demand(&self) -> u32 {
        u32::from(self.legacy_reserve) * self.charge(Class::Legacy)
            + u32::from(self.durable_max) * self.charge(Class::Durable)
            + u32::from(self.transient_max) * self.charge(Class::Transient)
            + u32::from(self.system_reserve) * self.charge(Class::System)
            + u32::from(self.pending_max) * self.pending_charge()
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

    /// Window a PCB of the class has once admitted, in bytes.
    pub fn window(&self, class: Class) -> u32 {
        match class {
            Class::Legacy | Class::System => self.tcp_wnd,
            Class::Durable => self.durable_window,
            Class::Transient => self.transient_window,
        }
    }

    /// Bytes by which accepting a pending PCB as `class` lowers `rcv_wnd`.
    /// Zero for the classes that are not accepted.
    pub fn window_cut(&self, class: Class) -> u32 {
        match class {
            Class::Durable | Class::Transient => {
                self.pending_window.saturating_sub(self.window(class))
            }
            _ => 0,
        }
    }

    /// Receive table pbuf limit of a class.
    pub fn table_pbufs(&self, class: Class) -> u16 {
        match class {
            Class::Legacy => self.legacy_table_pbufs,
            Class::Durable => self.durable_table_pbufs,
            Class::Transient => self.transient_table_pbufs,
            Class::System => 0,
        }
    }

    /// `TCP_OOSEQ_PBUFS_LIMIT` of a class.
    pub fn ooseq_pbufs(&self, class: Class) -> u16 {
        match class {
            Class::Legacy => self.ooseq_legacy,
            _ => self.ooseq_guest,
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
        if !self.integration {
            return Err(ConfigError::NoIntegrationEvidence);
        }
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
            || self.pending_window == 0
            || self.durable_window == 0
            || self.transient_window == 0
            || self.legacy_table_pbufs == 0
            || self.durable_table_pbufs == 0
            || self.transient_table_pbufs == 0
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
            || self.pending_window > self.tcp_wnd
            || self.durable_window > self.pending_window
            || self.transient_window > self.pending_window
            || self.durable_window < self.mss
            || self.transient_window < self.mss
        {
            return Err(ConfigError::Window);
        }
        for class in [Class::Legacy, Class::Durable, Class::Transient] {
            let needed = self.rx_limit(class).div_ceil(self.mss);
            if u32::from(self.table_pbufs(class)) < needed {
                return Err(ConfigError::TablePbufs);
            }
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
    /// Window the PCB has once admitted. The binding lowers `rcv_wnd` by
    /// `Config::window_cut` when it accepts a pending PCB.
    pub window: u32,
    /// Receive table pbuf limit of this stream.
    pub table_pbufs: u16,
    /// `TCP_OOSEQ_PBUFS_LIMIT` of this PCB.
    pub ooseq_pbufs: u16,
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
    recyclable: u16,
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
            recyclable: 0,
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
        self.closing_legacy.saturating_add(self.closing_other)
    }

    /// Closing PCBs the last census found that a new allocation reclaims.
    /// They are not counted against any reserve.
    pub fn recyclable(&self) -> u16 {
        self.recyclable
    }

    /// Set both closing pots from a census of what lwIP holds. A PCB lwIP
    /// freed without a callback stops counting, and a PCB this table did not
    /// see counts as other.
    pub fn reconcile(&mut self, census: Census) {
        self.closing_legacy = census.legacy;
        self.closing_other = census.other;
        self.recyclable = census.recyclable;
    }

    /// PCBs the table has committed, with reserves counted in full.
    pub fn committed(&self) -> u32 {
        self.committed_with(None)
    }

    /// Pbufs charged to live entries.
    pub fn pbufs_charged(&self) -> u32 {
        self.live()
            .map(|slot| match slot.phase {
                Phase::Pending => self.config.pending_charge(),
                Phase::Live(class) => self.config.charge(class),
            })
            .sum()
    }

    /// Unacknowledged transmit bytes over all entries.
    pub fn unacked_total(&self) -> u32 {
        self.live()
            .fold(0u32, |sum, slot| sum.saturating_add(slot.unacked))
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
        let sum = |class, extra: u16, closing: u16| {
            (u32::from(count(class)) + u32::from(extra) + u32::from(closing))
        };
        let legacy = sum(Class::Legacy, add(Class::Legacy), self.closing_legacy)
            .max(u32::from(cfg.legacy_reserve));
        let system = sum(Class::System, add(Class::System), self.closing_other)
            .max(u32::from(cfg.system_reserve));
        u32::from(self.count_pending() + u16::from(phase == Some(Phase::Pending)))
            + u32::from(count(Class::Durable) + add(Class::Durable))
            + u32::from(count(Class::Transient) + add(Class::Transient))
            + legacy
            + system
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
            table_pbufs: self.config.table_pbufs(class),
            ooseq_pbufs: self.config.ooseq_pbufs(class),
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
    /// closed every PCB, takes `census` after that and passes an epoch no
    /// identity still carries. PCBs still closing stay counted, in their pots.
    pub fn reset(&mut self, vm_epoch: u32, census: Census) -> Result<(), Refusal> {
        self.handles.reset(vm_epoch).map_err(refusal)?;
        self.slots = [None; N];
        self.closing_legacy = census.legacy;
        self.closing_other = census.other;
        self.recyclable = census.recyclable;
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

    fn proven() -> Config {
        Config {
            integration: true,
            ..Config::TARGET
        }
    }

    fn table() -> Admission<10> {
        Admission::new(proven(), 7).unwrap()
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
    fn target_is_refused_until_the_integration_evidence_is_recorded() {
        assert!(!Config::TARGET.integration);
        assert_eq!(
            Config::TARGET.check(),
            Err(ConfigError::NoIntegrationEvidence)
        );
        assert!(matches!(
            Admission::<10>::new(Config::TARGET, 7),
            Err(ConfigError::NoIntegrationEvidence)
        ));
        assert_eq!(proven().check(), Ok(()));
    }

    #[test]
    fn target_config_fits_the_pool_with_one_pbuf_to_spare() {
        let cfg = proven();
        // legacy: max(8, 3) + 3 = 11 each; durable: max(3, 1) + 1 = 4 each;
        // transient: max(2, 1) + 1 = 3; pending: one refused chain each.
        assert_eq!(cfg.charge(Class::Legacy), 11);
        assert_eq!(cfg.charge(Class::Durable), 4);
        assert_eq!(cfg.charge(Class::Transient), 3);
        assert_eq!(cfg.pending_charge(), 1);
        assert_eq!(cfg.pbuf_demand(), 22 + 16 + 3 + 2);
        assert_eq!(cfg.pool_pbufs - cfg.pbuf_spare, 44);
        // N55 held 6,400 B of one legacy stream in 9 pbufs: 8 in the table
        // and 1 refused chain, which is this formula for out-of-order limit 0.
        let quiet = Config {
            ooseq_legacy: 0,
            ..cfg
        };
        assert_eq!(quiet.charge(Class::Legacy), 9);
        // 4 durable + 2 legacy + 1 transient + 2 pending + 1 closing.
        assert_eq!(4 + 2 + 1 + 2 + 1, u32::from(cfg.pcbs));
        assert!(u32::from(EVIDENCE_PEAK_POOL_PBUFS) < u32::from(cfg.pool_pbufs));
    }

    #[test]
    fn tiny_and_out_of_order_segments_are_bounded_by_pbuf_counts_not_bytes() {
        // A byte window cannot bound pbufs: each segment pins a whole pbuf.
        // Only the table limit and the out-of-order limit do.
        let cfg = proven();
        let wider = Config {
            durable_window: 1600,
            ..cfg
        };
        assert_eq!(wider.charge(Class::Durable), cfg.charge(Class::Durable));
        // Allowing 6 out-of-order pbufs on guest PCBs raises the ceiling...
        let loose = Config {
            ooseq_guest: 6,
            ..cfg
        };
        assert_eq!(loose.charge(Class::Durable), 7 + 7);
        assert_eq!(loose.pending_charge(), 7);
        // ...which the pool cannot carry, so the configuration is refused.
        assert_eq!(loose.check(), Err(ConfigError::PbufCeiling));
        // The pending chains count even though a pending PCB has no table.
        let more = Config {
            ooseq_guest: 1,
            ..cfg
        };
        assert_eq!(more.pending_charge(), 2);
        assert_eq!(
            more.pbuf_demand(),
            22 + 4 * more.charge(Class::Durable) + more.charge(Class::Transient) + 4
        );
        // A table limit below what its byte limit needs can never be reached.
        let low = Config {
            durable_table_pbufs: 1,
            ..cfg
        };
        assert_eq!(low.check(), Err(ConfigError::TablePbufs));
    }

    #[test]
    fn pbufs_charged_follows_entries_including_pending_chains() {
        let mut adm = table();
        assert_eq!(adm.pbufs_charged(), 0);
        let pending = adm.admit_pending(A, EPOCH, T).unwrap();
        assert_eq!(adm.pbufs_charged(), 1);
        adm.accept(pending, Class::Durable, T).unwrap();
        assert_eq!(adm.pbufs_charged(), 4);
        adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        assert_eq!(adm.pbufs_charged(), 15);
    }

    #[test]
    fn host_windows_for_guest_peers_do_not_fit_the_pool_ceiling() {
        // At the stock window and a stock table, four stalled durable peers
        // held 20,000 B in 25 pbufs in N55. Charge each a table of 9 pbufs
        // and an unbounded-by-macro queue of 8 and the pool cannot carry it.
        let cfg = Config {
            durable_table_pbufs: 9,
            ooseq_guest: 8,
            ..proven()
        };
        assert_eq!(cfg.check(), Err(ConfigError::PbufCeiling));
    }

    #[test]
    fn full_model_needs_the_tested_pool_segments_and_heap() {
        let cfg = proven();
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
    fn windows_are_ordered_and_legacy_keeps_the_whole_window() {
        let cfg = proven();
        let legacy = Config {
            legacy_rx_limit: 1024,
            ..cfg
        };
        assert_eq!(legacy.check(), Err(ConfigError::Window));
        let wide = Config {
            pending_window: 6401,
            ..cfg
        };
        assert_eq!(wide.check(), Err(ConfigError::Window));
        // Accepting lowers the window, never raises it.
        let raise = Config {
            durable_window: 3200,
            ..cfg
        };
        assert_eq!(raise.check(), Err(ConfigError::Window));
        let small = Config {
            transient_window: 799,
            ..cfg
        };
        assert_eq!(small.check(), Err(ConfigError::Window));
        assert_eq!(cfg.window_cut(Class::Durable), 0);
        let cut = Config {
            pending_window: 3200,
            ..cfg
        };
        assert_eq!(cut.check(), Ok(()));
        assert_eq!(cut.window_cut(Class::Durable), 1600);
        assert_eq!(cut.window_cut(Class::Legacy), 0);
    }

    #[test]
    fn bad_configurations_are_refused() {
        let t = proven();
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
            ..proven()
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

    // ---- closing counts against what lwIP holds ----

    fn census(legacy: u16, other: u16, recyclable: u16) -> Census {
        Census {
            legacy,
            other,
            recyclable,
        }
    }

    /// A close that lwIP finishes in TIME_WAIT and later recycles silently.
    fn close_one(adm: &mut Admission<10>, owner: Owner) -> Closing {
        let grant = peer(adm, owner, Class::Durable).unwrap();
        adm.begin_close(grant.identity).unwrap()
    }

    #[test]
    fn recycled_time_wait_pcbs_stop_consuming_capacity_at_reconcile() {
        let mut adm = table();
        // Without a census every close stays counted: capacity leaks away.
        for _ in 0..3 {
            close_one(&mut adm, A);
        }
        assert_eq!(adm.closing(), 3);
        assert_eq!(adm.committed(), 2 + 3);
        // lwIP holds those PCBs in TIME_WAIT: a new allocation reclaims them.
        adm.reconcile(census(0, 0, 3));
        assert_eq!(adm.closing(), 0);
        assert_eq!(adm.recyclable(), 3);
        assert_eq!(adm.committed(), 3);
        for owner in [A, A, B, B] {
            peer(&mut adm, owner, Class::Durable).unwrap();
        }
        invariants(&adm);
    }

    #[test]
    fn repeated_close_and_recycle_never_exhausts_the_pool() {
        let mut adm = table();
        let mut refused_without_census = 0;
        for cycle in 0..1_000u32 {
            let owner = if cycle % 2 == 0 { A } else { B };
            match peer(&mut adm, owner, Class::Durable) {
                Ok(grant) => {
                    adm.begin_close(grant.identity).unwrap();
                }
                Err(_) => refused_without_census += 1,
            }
            // Every 11th cycle lwIP has recycled what it held.
            if cycle % 11 == 10 {
                adm.reconcile(census(0, 0, adm.closing()));
            }
            invariants(&adm);
            // The reserves are intact whatever the closing count.
            assert!(
                adm.admit(Class::Legacy, WORKER, EPOCH, T)
                    .map(|g| adm.release(g.identity))
                    .is_ok()
            );
        }
        // The count is bounded by the pool, and each census frees it.
        assert!(adm.closing() <= 10);
        adm.reconcile(census(0, 0, 0));
        assert_eq!(adm.closing(), 0);
        peer(&mut adm, A, Class::Durable).unwrap();
        // Some cycles hit the full pool between censuses: that is the
        // conservative side, and the census is what ends it.
        assert!(refused_without_census > 0);
    }

    #[test]
    fn a_census_also_counts_pcbs_the_table_never_saw() {
        let mut adm = table();
        adm.reconcile(census(0, 2, 0));
        assert_eq!(adm.closing(), 2);
        assert_eq!(adm.committed(), 2 + 2);
        // The same census again changes nothing.
        adm.reconcile(census(0, 2, 0));
        assert_eq!(adm.closing(), 2);
    }

    #[test]
    fn a_census_sets_each_pot_and_never_underflows_a_closed_call() {
        let mut adm = table();
        let legacy = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        assert_eq!(adm.begin_close(legacy.identity), Ok(Closing::Legacy));
        close_one(&mut adm, A);
        close_one(&mut adm, A);
        assert_eq!((adm.closing_legacy, adm.closing_other), (1, 2));
        adm.reconcile(census(0, 2, 1));
        assert_eq!((adm.closing_legacy, adm.closing_other), (0, 2));
        adm.reconcile(census(1, 0, 1));
        assert_eq!((adm.closing_legacy, adm.closing_other), (1, 0));
        assert_eq!(adm.recyclable(), 1);
        assert_eq!(adm.closed(Closing::Other), Err(Refusal::Invalid));
        assert_eq!(adm.closed(Closing::Legacy), Ok(()));
        assert_eq!(adm.closed(Closing::Legacy), Err(Refusal::Invalid));
    }

    /// Two live legacy transfers, one closing legacy PCB and one closing
    /// durable PCB. The system reserve must stay available whichever PCB
    /// retires to TIME_WAIT first.
    fn two_legacy_one_closing_each(adm: &mut Admission<10>) -> (Identity, Identity) {
        let live = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        let ending = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        assert_eq!(adm.begin_close(ending.identity), Ok(Closing::Legacy));
        // The second legacy place: a new transfer replaces the closing one.
        let second = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        close_one(adm, A);
        (live.identity, second.identity)
    }

    #[test]
    fn durable_retiring_first_keeps_the_system_reserve_available() {
        let mut adm = table();
        two_legacy_one_closing_each(&mut adm);
        assert_eq!((adm.closing_legacy, adm.closing_other), (1, 1));
        // 2 live legacy + 1 closing legacy = 3, system pot 1: 4 committed.
        assert_eq!(adm.committed(), 4);
        // The closing durable PCB goes to TIME_WAIT and is recycled; the
        // legacy one is still in FIN_WAIT_2.
        adm.reconcile(census(1, 0, 1));
        assert_eq!((adm.closing_legacy, adm.closing_other), (1, 0));
        assert_eq!(adm.committed(), 4);
        // The system reserve is whole: admit it, and fill the rest.
        let system = adm.admit(Class::System, WORKER, EPOCH, T).unwrap();
        assert_eq!(adm.committed(), 4);
        for owner in [A, A, B, B] {
            peer(&mut adm, owner, Class::Durable).unwrap();
        }
        peer(&mut adm, WORKER, Class::Transient).unwrap();
        adm.admit_pending(A, EPOCH, T).unwrap();
        assert_eq!(adm.committed(), 10);
        assert!(adm.handles.check(system.identity).is_ok());
        invariants(&adm);
    }

    #[test]
    fn legacy_retiring_first_keeps_the_legacy_place_of_the_live_transfers() {
        let mut adm = table();
        two_legacy_one_closing_each(&mut adm);
        // Opposite order: the legacy PCB retires, the durable one is still
        // in FIN_WAIT_1.
        adm.reconcile(census(0, 1, 1));
        assert_eq!((adm.closing_legacy, adm.closing_other), (0, 1));
        assert_eq!(adm.committed(), 3);
        // The system reserve holds the closing durable PCB's place, so a
        // system entry still fits within the same commitment.
        adm.admit(Class::System, WORKER, EPOCH, T).unwrap();
        assert_eq!(adm.committed(), 4);
        // Then the durable PCB retires too: both pots are empty.
        adm.reconcile(census(0, 0, 2));
        assert_eq!(adm.closing(), 0);
        assert_eq!(adm.committed(), 3);
        invariants(&adm);
    }

    #[test]
    fn a_total_of_one_would_have_charged_the_wrong_reserve() {
        // The review case in numbers: held total 1 is the legacy PCB. Charged
        // as other it would also fill the system place and leave one fewer
        // place for normal clients once two other PCBs close later.
        let mut adm = table();
        two_legacy_one_closing_each(&mut adm);
        close_one(&mut adm, B);
        assert_eq!((adm.closing_legacy, adm.closing_other), (1, 2));
        adm.reconcile(census(1, 0, 2));
        assert_eq!((adm.closing_legacy, adm.closing_other), (1, 0));
        // 3 legacy places, 1 system place.
        assert_eq!(adm.committed(), 4);
    }

    #[test]
    fn a_held_pcb_with_a_pending_fin_counts_until_the_fin_goes_out() {
        // tcp_close could not send the FIN (TF_CLOSEPEND): the PCB is still
        // ESTABLISHED or CLOSE_WAIT in the active list, owned by no entry.
        let mut adm = table();
        let first = peer(&mut adm, A, Class::Durable).unwrap();
        let second = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        assert_eq!(adm.begin_close(first.identity), Ok(Closing::Other));
        assert_eq!(adm.begin_close(second.identity), Ok(Closing::Legacy));
        // Both are held, nothing is recyclable.
        adm.reconcile(census(1, 1, 0));
        assert_eq!(adm.closing(), 2);
        assert_eq!(adm.recyclable(), 0);
        // The reserves already hold these places: 1 legacy and 1 system.
        assert_eq!(adm.committed(), 3);
        // The FINs go out (FIN_WAIT_1): still held.
        adm.reconcile(census(1, 1, 0));
        assert_eq!((adm.closing_legacy, adm.closing_other), (1, 1));
        // The other PCB reaches LAST_ACK and is recyclable, the legacy one is
        // FIN_WAIT_2 and stays held.
        adm.reconcile(census(1, 0, 1));
        assert_eq!((adm.closing_legacy, adm.closing_other), (1, 0));
        assert_eq!(adm.recyclable(), 1);
        // A held PCB beyond the reserve is what takes capacity from clients.
        adm.reconcile(census(1, 3, 0));
        assert_eq!(adm.committed(), 2 + 3);
    }

    #[test]
    fn a_vm_reset_keeps_each_pot_that_lwip_still_holds() {
        let mut adm = table();
        two_legacy_one_closing_each(&mut adm);
        // After the reset the legacy PCB is still in FIN_WAIT_2 and the
        // durable one was recycled.
        adm.reset(8, census(1, 0, 1)).unwrap();
        assert_eq!((adm.closing_legacy, adm.closing_other), (1, 0));
        assert_eq!(adm.recyclable(), 1);
        // Legacy: max(0 + 1, 2) = 2, system: 1.
        assert_eq!(adm.committed(), 3);
        let fresh = Owner {
            vm_epoch: 8,
            ..WORKER
        };
        adm.admit(Class::Legacy, fresh, EPOCH, T).unwrap();
        adm.admit(Class::Legacy, fresh, EPOCH, T).unwrap();
        // The second live legacy entry plus the closing one use 3 places.
        assert_eq!(adm.committed(), 4);
        adm.reconcile(census(0, 0, 1));
        assert_eq!(adm.committed(), 3);
    }

    #[test]
    fn pot_counts_cannot_overflow_the_sums() {
        let mut adm = table();
        adm.reconcile(census(u16::MAX, u16::MAX, u16::MAX));
        assert_eq!(adm.closing(), u16::MAX);
        assert_eq!(adm.committed(), 2 * u32::from(u16::MAX));
        assert_eq!(adm.admit_pending(A, EPOCH, T), Err(Refusal::PoolFull));
        // Reported transmit bytes of every entry at the maximum.
        let mut adm = table();
        let ids: Vec<_> = (0..4)
            .map(|_| adm.admit(Class::Legacy, WORKER, EPOCH, T))
            .filter_map(Result::ok)
            .collect();
        for grant in &ids {
            adm.set_unacked(grant.identity, u32::MAX).unwrap();
        }
        assert_eq!(adm.unacked_total(), u32::MAX);
    }

    #[test]
    fn a_system_pcb_holds_no_pbufs_unless_the_configuration_says_so() {
        let mut adm = table();
        adm.admit(Class::System, WORKER, EPOCH, T).unwrap();
        assert_eq!(adm.pbufs_charged(), 0);
        let cfg = Config {
            system_pbufs: 1,
            ..proven()
        };
        assert_eq!(cfg.pbuf_demand(), proven().pbuf_demand() + 1);
        let mut adm = Admission::<10>::new(cfg, 7).unwrap();
        adm.admit(Class::System, WORKER, EPOCH, T).unwrap();
        assert_eq!(adm.pbufs_charged(), 1);
        // The demand at full caps still has to fit.
        let big = Config {
            system_pbufs: 2,
            ..proven()
        };
        assert_eq!(big.check(), Err(ConfigError::PbufCeiling));
    }

    #[test]
    fn mixed_class_reserves_hold_through_closing_and_recycling() {
        let mut adm = table();
        // Legacy 2 (one closing), system 1, durable 4, transient 1, pending 1.
        let first = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        assert_eq!(adm.begin_close(first.identity), Ok(Closing::Legacy));
        adm.admit(Class::System, WORKER, EPOCH, T).unwrap();
        for owner in [A, A, B, B] {
            peer(&mut adm, owner, Class::Durable).unwrap();
        }
        peer(&mut adm, WORKER, Class::Transient).unwrap();
        // 1 legacy + 1 closing legacy + 1 system + 5 = 8, plus 1 pending = 9.
        adm.admit_pending(A, EPOCH, T).unwrap();
        assert_eq!(adm.committed(), 9);
        // A third legacy transfer needs a place beyond the reserve: the
        // closing PCB still holds one, and one room is left.
        let third = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        assert_eq!(adm.committed(), 10);
        // Now nothing normal fits.
        assert_eq!(adm.admit_pending(B, EPOCH, T), Err(Refusal::PoolFull));
        assert_eq!(
            adm.admit(Class::Durable, WORKER, EPOCH, T),
            Err(Refusal::ClassFull(Class::Durable))
        );
        // lwIP recycled the legacy PCB in TIME_WAIT: its place is free again.
        adm.reconcile(census(0, 0, 1));
        assert_eq!(adm.committed(), 9);
        adm.admit_pending(B, EPOCH, T).unwrap();
        assert_eq!(adm.committed(), 10);
        // Closing a durable peer uses the system reserve first.
        let durable = adm.admit(Class::Durable, WORKER, EPOCH, T);
        assert_eq!(durable, Err(Refusal::ClassFull(Class::Durable)));
        assert!(adm.handles.check(third.identity).is_ok());
        invariants(&adm);
    }

    #[test]
    fn interface_change_then_census_agrees_with_what_lwip_holds() {
        let mut adm = table();
        let durable = peer(&mut adm, A, Class::Durable).unwrap();
        let closing = peer(&mut adm, B, Class::Durable).unwrap();
        adm.begin_close(closing.identity).unwrap();
        let legacy = adm.admit(Class::Legacy, WORKER, EPOCH, T).unwrap();
        let mut visited = Vec::new();
        adm.release_old_interface(EPOCH + 1, |identity| visited.push(identity));
        assert_eq!(visited, vec![durable.identity, legacy.identity]);
        // The caller aborted both visited PCBs, which frees them at once. The
        // closing PCB from before is still there until the census says so.
        assert_eq!(adm.closing(), 1);
        adm.reconcile(census(0, 0, 0));
        assert_eq!(adm.closing(), 0);
        // New admissions use the new epoch only.
        let fresh = adm.admit_pending(A, EPOCH + 1, T).unwrap();
        assert_eq!(fresh.interface_epoch, EPOCH + 1);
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
        assert_eq!(adm.reset(7, Census::default()), Err(Refusal::Invalid));
        assert_eq!(adm.count_class(Class::Durable), 1);
        adm.reset(8, Census::default()).unwrap();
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
        assert_eq!((legacy.table_pbufs, legacy.ooseq_pbufs), (8, 2));
        assert_eq!((durable.rx_limit, durable.window), (1024, 1600));
        assert_eq!((durable.table_pbufs, durable.ooseq_pbufs), (3, 0));
        assert_eq!((transient.rx_limit, transient.window), (1024, 1600));
        assert_eq!(transient.table_pbufs, 2);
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
            let pick = (next() % 16) as usize;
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
                13 if next() % 3 == 0 => {
                    // lwIP recycled some closing PCBs without telling us.
                    let legacy = (next() % (u32::from(adm.closing_legacy) + 1)) as u16;
                    let other = (next() % (u32::from(adm.closing_other) + 1)) as u16;
                    adm.reconcile(census(legacy, other, 0));
                    closing.clear();
                    closing.extend((0..legacy).map(|_| Closing::Legacy));
                    closing.extend((0..other).map(|_| Closing::Other));
                    Ok(())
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
