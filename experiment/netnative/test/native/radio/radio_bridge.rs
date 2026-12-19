// SPDX-License-Identifier: Apache-2.0
//! Test-only service for the N52 binding host test: the core 0 side that N45
//! will write, in miniature, over the real N47 claims, N51 mode machine and
//! N26 scan rules.
//!
//! run.sh copies abi.rs, handles.rs, claim.rs, scan.rs, station.rs and mode.rs
//! unchanged into net/ next to this file and builds them as one static
//! library, which the unix port links. Nothing in the firmware crate changes.
//!
//! What this file decides: only what the service table of znet_radio.h needs
//! around the machines. Every claim, authorization, switch, deadline, release
//! and forced stop is a call of `Claims` or `Mode`. The drivers are a scripted
//! fake (`World`, after the one in mode.rs's tests): it records the actions
//! in order, never shows both interface bits and holds synthetic data only.
//! The scan table is the real `Scan`.

#![allow(dead_code)]

mod net {
    pub mod abi;
    pub mod claim;
    pub mod handles;
    pub mod mode;
    pub mod scan;
    pub mod station;
}

use net::abi::{
    LINK_CAUSE_AUTH, LINK_CAUSE_DRIVER, LINK_CAUSE_NOT_FOUND, LINK_DHCP_CLIENT_BOUND, LINK_DHCP_OFF,
    LINK_DHCP_SERVER, LINK_HAS_ADDRESS, LINK_HAS_BSSID, LINK_HAS_CHANNEL, LINK_HAS_DNS,
    LINK_HAS_GATEWAY, LINK_HAS_MAC, LINK_HAS_POWER_SAVE, LINK_HAS_RSSI, LINK_HAS_SSID,
    LINK_MODE_HOTSPOT, LINK_MODE_OFF, LINK_MODE_STATION, LINK_PHASE_STOPPING, LINK_PHASE_UP, LinkCause,
    LinkSnapshot, Limits,
};
use net::claim::{ClaimError, Claims, Grant};
use net::handles::Owner;
use net::mode::*;
use net::scan::{Kind as ScanKind, Scan, Station as ScanStation};
use std::sync::Mutex;

const OK: i32 = 0;
const E_BUSY: i32 = -1;
const E_PERM: i32 = -2;
const E_INVAL: i32 = -3;
const E_NOMEM: i32 = -4;

const STATUS_BUSY: i32 = -4;
const STATUS_IO: i32 = -7;

unsafe extern "C" {
    fn znr_publish_link(snapshot: *const LinkSnapshot, error: i32);
    fn znr_request_reboot();
}

#[repr(C)]
pub struct ZGrant {
    slot: u8,
    takeover: u8,
    generation: u32,
    sequence: u32,
}

#[repr(C)]
pub struct ZTarget {
    kind: u8,
    has_ssid: u8,
    has_key: u8,
    has_bssid: u8,
    ssid_len: u8,
    key_len: u8,
    channel: u8,
    reserved: u8,
    ssid: [u8; 32],
    key: [u8; 64],
    bssid: [u8; 6],
    pad: [u8; 2],
}

#[repr(C)]
pub struct ZConfig {
    fields: u8,
    power: u8,
    country: [u8; 2],
}

#[repr(C)]
pub struct ZCaps {
    flags: u8,
    max_clients: u8,
    channel_min: u8,
    channel_max: u8,
    country: [u8; 2],
    power_modes: u8,
    measured_valid: u8,
    compiled: Limits,
    measured: Limits,
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum ApFault {
    None,
    DhcpBind,
    DhcpNotApOnly,
    OpenInstead,
    KeyedInstead,
    BothBits,
    Driver,
    Pending,
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Join {
    Up,
    Fail(LinkCause),
    Pending,
}

/// Synthetic names only.
const SAVED_SSID: &[u8] = b"zn-saved-net";
const COUNTRIES: [[u8; 2]; 2] = [*b"XX", *b"YY"];
const MAC: [u8; 6] = [2, 0, 0, 0, 0, 1];
const MAX_CLIENTS: usize = 4;

struct World {
    now: u32,
    vm_epoch: u32,
    mode: Mode,
    claims: Claims,
    scan: Scan,
    probe: Probe,
    sta: bool,
    ap: bool,
    address: bool,
    route: bool,
    dns: bool,
    resolver_epoch: u32,
    // Script.
    scan_stalls: bool,
    ap_fault: ApFault,
    join: Join,
    stop_fails: bool,
    reserve_ok: bool,
    // What the driver was last told.
    ssid: Vec<u8>,
    want_ssid: Vec<u8>,
    want_kind: u8,
    channel: u8,
    protected: bool,
    country: [u8; 2],
    power: u8,
    clients: usize,
    // Records.
    log: Vec<&'static str>,
    keys_seen: u32,
    rebooted: u32,
    retired: u32,
    last: Option<(u32, u32, u8, u8, u8, u32, u8)>,
}

impl World {
    fn new() -> Self {
        World {
            now: 100,
            vm_epoch: 1,
            mode: Mode::new(1, 0),
            claims: Claims::new(),
            scan: Scan::new(),
            probe: Probe {
                traffic: false,
                trial: false,
                writing: false,
                scan_busy: false,
                saved: true,
            },
            sta: false,
            ap: false,
            address: false,
            route: false,
            dns: false,
            resolver_epoch: 1,
            scan_stalls: false,
            ap_fault: ApFault::None,
            join: Join::Up,
            stop_fails: false,
            reserve_ok: true,
            ssid: Vec::new(),
            want_ssid: Vec::new(),
            want_kind: 0,
            channel: 0,
            protected: false,
            country: *b"XX",
            power: ZN_BALANCED,
            clients: 0,
            log: Vec::new(),
            keys_seen: 0,
            rebooted: 0,
            retired: 0,
            last: None,
        }
    }

    fn owner(&self, slot: u8, generation: u32) -> Owner {
        Owner {
            vm_epoch: self.vm_epoch,
            slot,
            generation,
        }
    }

    fn grant_of(&self, g: &ZGrant) -> Grant {
        Grant {
            owner: self.owner(g.slot, g.generation),
            takeover: g.takeover != 0,
            sequence: g.sequence,
        }
    }

    fn live(&self, g: &ZGrant) -> bool {
        self.claims.holder() == Some(self.grant_of(g))
    }

    fn interfaces(&self) -> Interfaces {
        Interfaces {
            station: self.sta,
            ap: self.ap,
        }
    }

    fn channel_range(&self) -> (u8, u8) {
        if self.country == *b"YY" { (1, 13) } else { (1, 11) }
    }

    /// The snapshot: owned fields from `Mode`, readings from the driver.
    fn snapshot(&self) -> LinkSnapshot {
        let mut s = LinkSnapshot {
            interface_epoch: 0,
            sequence: 0,
            valid: LINK_HAS_MAC,
            address: [0; 4],
            netmask: [0; 4],
            gateway: [0; 4],
            dns: [0; 4],
            ssid: [0; 32],
            mac: MAC,
            bssid: [0; 6],
            rssi: 0,
            ssid_length: 0,
            channel: 0,
            mode: 0,
            phase: 0,
            cause: 0,
            dhcp: LINK_DHCP_OFF,
            power_save: 0,
            reserved: [0; 3],
        };
        self.mode.fill(&mut s);
        let named = (self.sta || self.ap) && s.phase != LINK_PHASE_STOPPING;
        if named {
            let n = self.ssid.len().min(32);
            s.ssid[..n].copy_from_slice(&self.ssid[..n]);
            s.ssid_length = n as u8;
            s.valid |= LINK_HAS_SSID;
        }
        if s.phase == LINK_PHASE_UP && s.mode == LINK_MODE_STATION {
            s.valid |= LINK_HAS_BSSID
                | LINK_HAS_CHANNEL
                | LINK_HAS_RSSI
                | LINK_HAS_ADDRESS
                | LINK_HAS_GATEWAY
                | LINK_HAS_DNS
                | LINK_HAS_POWER_SAVE;
            s.bssid = [2, 0, 0, 0, 0, 9];
            s.channel = 6;
            s.rssi = -51;
            s.address = [10, 0, 0, 7];
            s.netmask = [255, 255, 255, 0];
            s.gateway = [10, 0, 0, 1];
            s.dns = [10, 0, 0, 1];
            s.dhcp = LINK_DHCP_CLIENT_BOUND;
            s.power_save = (self.power != ZN_POWER_OFF) as u8;
        }
        if s.phase == LINK_PHASE_UP && s.mode == LINK_MODE_HOTSPOT {
            s.valid |= LINK_HAS_CHANNEL | LINK_HAS_ADDRESS | LINK_HAS_POWER_SAVE;
            s.channel = if self.channel == 0 { 6 } else { self.channel };
            s.address = [192, 168, 4, 1];
            s.netmask = [255, 255, 255, 0];
            s.dhcp = LINK_DHCP_SERVER;
            s.power_save = (self.power != ZN_POWER_OFF) as u8;
        }
        s
    }

    fn publish(&mut self, error: i32, force: bool) {
        assert!(!(self.sta && self.ap), "both interface bits raised");
        let s = self.snapshot();
        let key = (
            s.interface_epoch,
            s.sequence,
            s.mode,
            s.phase,
            s.cause,
            s.valid,
            s.power_save,
        );
        if force || self.last != Some(key) {
            self.last = Some(key);
            unsafe { znr_publish_link(&s, error) };
        }
    }

    /// After every call into the machines: publish a change, then the report
    /// of a finished switch (an error if it did not end as asked).
    fn settle(&mut self) {
        self.publish(0, false);
        while let Some(r) = self.mode.take_report() {
            let error = match r.outcome {
                Outcome::Ready | Outcome::Stopped => 0,
                Outcome::Aborted(_) => STATUS_BUSY,
                Outcome::Failed(_) | Outcome::Reboot => STATUS_IO,
            };
            if r.outcome == Outcome::Reboot {
                self.rebooted += 1;
                unsafe { znr_request_reboot() };
            }
            if error != 0 {
                self.publish(error, true);
            }
        }
    }

    fn pump(&mut self, mut action: Action) {
        let mut guard = 0;
        while action != Action::None {
            guard += 1;
            assert!(guard < 40, "no end");
            self.log.push(name(action));
            let ev = self.exec(action);
            self.publish(0, false);
            let Some(ev) = ev else { break };
            action = self.mode.event(self.now, &self.probe, &mut self.claims, ev);
        }
        self.settle();
    }

    fn exec(&mut self, action: Action) -> Option<Event> {
        match action {
            Action::None => None,
            Action::ResetScan => {
                let st = ScanStation {
                    ap: self.ap,
                    active: self.sta,
                    status: 0,
                    epoch: self.mode.link().interface_epoch,
                };
                let fx = self.scan.reset(&st);
                if fx.deactivate {
                    self.sta = false;
                }
                self.probe.scan_busy = self.scan_stalls;
                (!self.scan_stalls).then_some(Event::ScanIdle)
            }
            Action::Retire => {
                self.retired += 1;
                Some(Event::Retired)
            }
            Action::StopStation => {
                self.sta = false;
                Some(Event::Stopped(!self.stop_fails))
            }
            Action::StopAp => {
                self.ap = false;
                self.protected = false;
                Some(Event::Stopped(!self.stop_fails))
            }
            Action::Clear { epoch } => {
                self.address = false;
                self.route = false;
                self.dns = false;
                self.resolver_epoch = epoch;
                self.ssid.clear();
                Some(Event::Cleared(Torn {
                    interfaces: self.interfaces(),
                    address: self.address,
                    route: self.route,
                    dns: self.dns,
                }))
            }
            Action::StartStation { epoch } => {
                assert!(!self.ap, "station raised beside the access point");
                self.sta = true;
                self.ssid = if self.want_kind == 1 && !self.want_ssid.is_empty() {
                    self.want_ssid.clone()
                } else {
                    SAVED_SSID.to_vec()
                };
                match self.join {
                    Join::Up => {
                        self.address = true;
                        self.route = true;
                        self.dns = true;
                        Some(Event::StationUp {
                            epoch,
                            interfaces: self.interfaces(),
                        })
                    }
                    Join::Fail(cause) => Some(Event::StationFailed { epoch, cause }),
                    Join::Pending => None,
                }
            }
            Action::StartAp { epoch, protected } => {
                assert!(!self.sta, "access point raised beside the station");
                self.ssid = self.want_ssid.clone();
                self.ap = true;
                self.address = true;
                self.protected = protected;
                let mut report = ApReport {
                    interfaces: self.interfaces(),
                    protected,
                    dhcp_status: 0,
                    dhcp_ap_only: true,
                };
                match self.ap_fault {
                    ApFault::None => {}
                    ApFault::DhcpBind => report.dhcp_status = -98,
                    ApFault::DhcpNotApOnly => report.dhcp_ap_only = false,
                    ApFault::OpenInstead => report.protected = false,
                    ApFault::KeyedInstead => report.protected = true,
                    ApFault::BothBits => report.interfaces.station = true,
                    ApFault::Driver => {
                        return Some(Event::ApFailed {
                            epoch,
                            cause: LINK_CAUSE_DRIVER,
                        });
                    }
                    ApFault::Pending => return None,
                }
                Some(Event::ApUp { epoch, report })
            }
            Action::Reboot => None,
        }
    }
}

const ZN_POWER_OFF: u8 = 0;
const ZN_BALANCED: u8 = 1;

fn name(a: Action) -> &'static str {
    match a {
        Action::None => "none",
        Action::ResetScan => "reset_scan",
        Action::Retire => "retire",
        Action::StopStation => "stop_station",
        Action::StopAp => "stop_ap",
        Action::Clear { .. } => "clear",
        Action::StartStation { .. } => "start_station",
        Action::StartAp { .. } => "start_ap",
        Action::Reboot => "reboot",
    }
}

static WORLD: Mutex<Option<World>> = Mutex::new(None);

fn with<R>(f: impl FnOnce(&mut World) -> R) -> R {
    let mut g = WORLD.lock().unwrap_or_else(|e| e.into_inner());
    f(g.get_or_insert_with(World::new))
}

fn map_claim(e: ClaimError) -> i32 {
    match e {
        ClaimError::Busy => E_BUSY,
        ClaimError::NotOwner | ClaimError::Stale => E_PERM,
        ClaimError::Exhausted => E_NOMEM,
    }
}

fn map_refused(r: Refused) -> i32 {
    match r {
        Refused::Claim(e) => map_claim(e),
        Refused::Switching | Refused::Busy => E_BUSY,
        Refused::Invalid => E_INVAL,
        Refused::NoSpace => E_NOMEM,
    }
}

// ---- the service table of znet_radio.h --------------------------------------

/// # Safety
/// Pointers come from znet_radio.c and are valid for the call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zrb_claim(
    slot: u8,
    generation: u32,
    takeover: i32,
    out: *mut ZGrant,
    fresh: *mut i32,
) -> i32 {
    with(|w| {
        let owner = w.owner(slot, generation);
        let before = w.claims.holder();
        match w.claims.claim(owner, takeover != 0) {
            Ok(g) => {
                unsafe {
                    *out = ZGrant {
                        slot,
                        takeover: g.takeover as u8,
                        generation,
                        sequence: g.sequence,
                    };
                    *fresh = before.is_none() as i32;
                }
                OK
            }
            Err(e) => map_claim(e),
        }
    })
}

/// # Safety
/// `g` is valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zrb_release(g: *const ZGrant) -> i32 {
    let g = unsafe { &*g };
    with(|w| {
        if !w.live(g) {
            return E_PERM;
        }
        let owner = w.owner(g.slot, g.generation);
        match w.mode.release(w.now, &w.probe, &mut w.claims, owner) {
            Ok(a) => {
                w.pump(a);
                OK
            }
            Err(e) => map_claim(e),
        }
    })
}

/// # Safety
/// Pointers are valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zrb_switch(g: *const ZGrant, t: *const ZTarget) -> i32 {
    let (g, t) = unsafe { (&*g, &*t) };
    with(|w| {
        if t.has_key != 0 {
            w.keys_seen += 1;
        }
        let (lo, hi) = w.channel_range();
        let channel_ok = t.channel == 0 || (lo..=hi).contains(&t.channel);
        let target = match t.kind {
            0 => Target::Off,
            1 => Target::Station,
            _ => Target::Hotspot {
                protected: t.has_key != 0,
            },
        };
        let checked = match t.kind {
            1 => channel_ok && (t.has_ssid != 0 || w.probe.saved),
            2 => channel_ok && t.ssid_len > 0,
            _ => true,
        };
        let req = Request {
            target,
            grant: w.grant_of(g),
            checked,
            reserved: w.reserve_ok,
        };
        // Name what the driver is told, only if the request is accepted.
        let old = (w.want_ssid.clone(), w.want_kind, w.channel);
        if t.kind != 0 {
            w.want_ssid = t.ssid[..t.ssid_len as usize].to_vec();
            w.want_kind = t.kind;
            w.channel = t.channel;
        }
        match w.mode.request(w.now, &w.probe, &mut w.claims, req) {
            Ok(a) => {
                w.pump(a);
                OK
            }
            Err(e) => {
                w.want_ssid = old.0;
                w.want_kind = old.1;
                w.channel = old.2;
                map_refused(e)
            }
        }
    })
}

/// # Safety
/// Pointers are valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zrb_configure(g: *const ZGrant, c: *const ZConfig) -> i32 {
    let (g, c) = unsafe { (&*g, &*c) };
    with(|w| {
        let grant = w.grant_of(g);
        if !w.mode.admitting() || w.probe.trial || w.probe.writing {
            return E_BUSY;
        }
        let country_change = c.fields & 2 != 0 && c.country != w.country;
        if c.fields & 2 != 0 && !COUNTRIES.contains(&c.country) {
            return E_INVAL;
        }
        // A new country restarts the radio: a disruption while it is in use.
        let disruptive = country_change && w.mode.mode() != LINK_MODE_OFF && w.probe.traffic;
        if let Err(e) = w.claims.authorize(grant, disruptive) {
            return map_claim(e);
        }
        if c.fields & 1 != 0 {
            w.power = c.power;
        }
        if c.fields & 2 != 0 {
            w.country = c.country;
        }
        let _ = w.claims.commit(grant, disruptive);
        w.publish(0, false);
        OK
    })
}

/// # Safety
/// `macs` holds `cap` entries.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zrb_clients(g: *const ZGrant, macs: *mut [u8; 6], cap: u32) -> i32 {
    let g = unsafe { &*g };
    with(|w| {
        // The grant is checked against the live claim in the same step that
        // reads the clients.
        if !w.live(g) {
            return E_PERM;
        }
        let l = w.mode.link();
        if l.mode != LINK_MODE_HOTSPOT || l.phase != LINK_PHASE_UP {
            return 0;
        }
        let n = w.clients.min(MAX_CLIENTS).min(cap as usize);
        for i in 0..n {
            unsafe { *macs.add(i) = [2, 0, 0, 0, 1, i as u8 + 1] };
        }
        n as i32
    })
}

/// # Safety
/// `out` is valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zrb_capabilities(out: *mut ZCaps) {
    with(|w| {
        let (lo, hi) = w.channel_range();
        let lim = Limits {
            stream_rx_bytes: 2048,
            stream_tx_bytes: 2048,
            peer_scratch_bytes: 1024,
            datagram_bytes: 512,
            lwip_heap_bytes: 16384,
            ws_message_bytes: 1024,
            http_head_bytes: 1024,
            http_target_bytes: 256,
            http_body_bytes: 1024,
            http_reply_bytes: 1024,
            http_head_ms: 5000,
            http_idle_ms: 5000,
            http_write_ms: 5000,
            http_request_ms: 20000,
            http_keepalive_ms: 5000,
            ws_close_ms: 2000,
            tcp_pcbs: 8,
            tcp_listeners: 2,
            tcp_pending: 4,
            tcp_peers: 4,
            tcp_transient: 2,
            udp_pcbs: 4,
            udp_guest: 2,
            udp_queued: 2,
            ws_queued: 2,
            dns_lookups: 2,
            http_fields: 16,
            http_keepalive_requests: 4,
        };
        unsafe {
            (*out).flags = 1 | 2 | 4 | 8;
            (*out).max_clients = MAX_CLIENTS as u8;
            (*out).channel_min = lo;
            (*out).channel_max = hi;
            (*out).country = w.country;
            (*out).power_modes = 0b111;
            (*out).measured_valid = 0;
            (*out).compiled = lim;
        }
    })
}

/// # Safety
/// `out` is valid.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zrb_holder(out: *mut ZGrant) -> i32 {
    with(|w| match w.claims.holder() {
        Some(g) => {
            unsafe {
                *out = ZGrant {
                    slot: g.owner.slot,
                    takeover: g.takeover as u8,
                    generation: g.owner.generation,
                    sequence: g.sequence,
                }
            };
            1
        }
        None => 0,
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zrb_owner_stopped(slot: u8, generation: u32) {
    with(|w| {
        let owner = w.owner(slot, generation);
        let a = w.mode.owner_stopped(w.now, &w.probe, &mut w.claims, owner);
        w.pump(a);
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zrb_force_stop(cause: u8) {
    with(|w| {
        let a = w.mode.force_stop(w.now, &w.probe, cause);
        w.pump(a);
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zrb_reset() {
    with(|w| {
        let a = w.mode.reset(w.now, &w.probe, &mut w.claims);
        w.pump(a);
        w.vm_epoch += 1;
    })
}

// ---- the script of the test --------------------------------------------------

/// Fresh world: radio off, no claim, everything succeeds.
#[unsafe(no_mangle)]
pub extern "C" fn zrb_world() {
    let mut g = WORLD.lock().unwrap_or_else(|e| e.into_inner());
    let old = g.take();
    let mut w = World::new();
    // The epoch and sequence of the radio continue; so does the claim table.
    if let Some(o) = old {
        w.vm_epoch = o.vm_epoch + 1;
        w.mode = Mode::new(o.mode.link().interface_epoch + 1, o.mode.link().sequence + 1);
        w.resolver_epoch = o.mode.link().interface_epoch + 1;
    }
    *g = Some(w);
}

#[unsafe(no_mangle)]
pub extern "C" fn zrb_set(knob: u32, value: u32) {
    with(|w| match knob {
        0 => w.probe.traffic = value != 0,
        1 => w.probe.trial = value != 0,
        2 => w.probe.writing = value != 0,
        3 => w.probe.saved = value != 0,
        4 => w.scan_stalls = value != 0,
        5 => w.stop_fails = value != 0,
        6 => w.reserve_ok = value != 0,
        7 => w.clients = value as usize,
        8 => {
            w.join = match value {
                0 => Join::Up,
                1 => Join::Pending,
                2 => Join::Fail(LINK_CAUSE_AUTH),
                _ => Join::Fail(LINK_CAUSE_NOT_FOUND),
            }
        }
        10 => w.probe.scan_busy = value != 0,
        9 => {
            w.ap_fault = match value {
                0 => ApFault::None,
                1 => ApFault::DhcpBind,
                2 => ApFault::OpenInstead,
                3 => ApFault::KeyedInstead,
                4 => ApFault::BothBits,
                5 => ApFault::Driver,
                6 => ApFault::DhcpNotApOnly,
                _ => ApFault::Pending,
            }
        }
        _ => {}
    })
}

/// Begin a physical scan in station mode (the real `Scan`), so a switch has
/// to reset it. Returns 1 if a scan runs.
#[unsafe(no_mangle)]
pub extern "C" fn zrb_scan_begin() -> i32 {
    with(|w| {
        let st = ScanStation {
            ap: w.ap,
            active: w.sta,
            status: 0,
            epoch: w.mode.link().interface_epoch,
        };
        match w.scan.request(ScanKind::Active, &st, false) {
            Ok(net::scan::Accepted::Start { reader, .. }) => {
                w.scan.started(reader, Ok(7), &st);
                w.probe.scan_busy = true;
                1
            }
            _ => 0,
        }
    })
}

/// Inject a driver report. kind: 1 StationUp, 2 StationFailed(AUTH), 3 ApUp
/// (ok), 4 ScanIdle. `delta` is added to the current interface epoch.
#[unsafe(no_mangle)]
pub extern "C" fn zrb_event(kind: u32, delta: i32) {
    with(|w| {
        let epoch = w.mode.link().interface_epoch.wrapping_add(delta as u32);
        let ev = match kind {
            1 => {
                w.sta = true;
                w.address = true;
                Event::StationUp {
                    epoch,
                    interfaces: w.interfaces(),
                }
            }
            2 => Event::StationFailed {
                epoch,
                cause: LINK_CAUSE_AUTH,
            },
            3 => Event::ApUp {
                epoch,
                report: ApReport {
                    interfaces: w.interfaces(),
                    protected: w.protected,
                    dhcp_status: 0,
                    dhcp_ap_only: true,
                },
            },
            _ => {
                w.probe.scan_busy = false;
                Event::ScanIdle
            }
        };
        let a = w.mode.event(w.now, &w.probe, &mut w.claims, ev);
        w.pump(a);
    })
}

#[unsafe(no_mangle)]
pub extern "C" fn zrb_advance(ms: u32) {
    with(|w| {
        w.now = w.now.wrapping_add(ms);
        let a = w.mode.tick(w.now, &w.probe, &mut w.claims);
        w.pump(a);
    })
}

/// Drain the action log as a comma-separated string. Returns its length.
///
/// # Safety
/// `buf` holds `cap` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zrb_log(buf: *mut u8, cap: u32, clear: i32) -> u32 {
    with(|w| {
        let s = w.log.join(",");
        let n = s.len().min(cap as usize);
        unsafe { std::ptr::copy_nonoverlapping(s.as_ptr(), buf, n) };
        if clear != 0 {
            w.log.clear();
        }
        n as u32
    })
}

/// 0 retire count, 1 reboots, 2 keys seen, 3 admitting, 4 retries suppressed,
/// 5 station bit, 6 ap bit, 7 resolver epoch, 8 power, 9 protected.
#[unsafe(no_mangle)]
pub extern "C" fn zrb_get(what: u32) -> u32 {
    with(|w| match what {
        0 => w.retired,
        1 => w.rebooted,
        2 => w.keys_seen,
        3 => w.mode.admitting() as u32,
        4 => w.mode.retries_suppressed() as u32,
        5 => w.sta as u32,
        6 => w.ap as u32,
        7 => w.resolver_epoch,
        8 => w.power as u32,
        _ => w.protected as u32,
    })
}
