// SPDX-License-Identifier: Apache-2.0
//! The system operation that ends every live legacy transfer for a reconnect.
//! Plan row N42.
//!
//! The contract is `_interrupt` in the V1 Wi-Fi module,
//! `experiment/netconfig/zeniba_wifi.py`. V1 reached into the private list of
//! the network service. Here the operation takes the transfer slots of N40 and
//! the holder of each slot, and nothing else of the service. The binding (N41,
//! N43) calls it from its [`Service::interrupt`](super::join::Service::interrupt)
//! on core 0, between dispatcher runs, as V1 does.
//!
//! # What it does
//!
//! [`interrupt`] visits each occupied slot once, in slot order. A transfer
//! that is closed or has ended is not touched: a closed one is cancelled by
//! the next [`poll`](super::transfer::poll), an ended one keeps its result and
//! its pending `EV_END`. For every other transfer, in any phase including
//! [`Phase::Drain`](super::transfer::Phase::Drain):
//!
//! - A live holder (system code, or an instance that [`Instances`] reports as
//!   running) gets one `EV_END` with [`EndCode::Link`] and the detail
//!   [`LINK_RECONNECT`]. The slot stays occupied until the owner has the end.
//!   Unread body bytes are dropped. The count passed in `ended` goes up by
//!   one.
//! - A stopped holder gets [`EndCode::Stopped`]. That end is silent: no event
//!   is queued and the slot is emptied at once. It is not counted.
//!
//! Each transfer ends in [`Transfer::finish`], the only way to end one, so
//! the lookup and the stream are released exactly once and a second call of
//! the operation finds nothing to do: no second error, no replay of an end
//! that is queued, no change of a result.
//!
//! # Per transfer, not per owner
//!
//! The unit is the transfer, as in V1. An instance that holds two live
//! transfers gets two `EV_END`, one for each transfer ID, and the count goes
//! up by two. A visitor over handles runs once per resource, so a caller that
//! wants one error per owner must remove the duplicates itself. This
//! operation never visits a slot twice, so duplicate holders cannot make it
//! end or count a transfer twice.
//!
//! # Who is alive
//!
//! A holder is an [`Owner`]: VM epoch, slot and generation, taken by the
//! runtime and never from a guest argument. [`Instances::alive`] answers for
//! the whole triple. A slot that a new instance has reused has a new
//! generation, so a transfer of the old instance is stopped even though its
//! slot is running. An owner of an earlier VM epoch is stopped. The N13 table
//! `znl_begin` and `znl_stop_slot` keeps exactly this: the live generation of
//! each slot and the current epoch.
//!
//! # Caller duties
//!
//! - Run on core 0, with no [`poll`](super::transfer::poll) in progress on
//!   another call stack.
//! - Keep `holders` as long as the slots: the holder of a slot is written when
//!   the transfer is opened and never changed.
//! - Pass the [`Schedule`] of the pass if one is suspended, so the ended
//!   indices drop out of the rest of that pass. A schedule between passes
//!   needs nothing.
//! - Afterwards run the usual [`Transfer::deliver`] step to post the ends.
//!
//! # Differences from V1
//!
//! - V1 snapshots the live list under the service lock and then ends each
//!   transfer, so `_finish` may raise part way and `count` is right up to
//!   there. The native calls of [`Net`] cannot fail, so this never stops
//!   part way. `ended` is still added to as each end happens.
//! - V1 counts a system transfer. So does this one.

use super::handles::Owner;
use super::http::legacy::EndCode;
use super::join::LINK_RECONNECT;
use super::schedule::Schedule;
use super::transfer::{Net, Transfer};

/// Who opened a transfer.
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub enum Holder {
    /// System code. Always alive, and its transfers post no events.
    System,
    /// An app instance.
    Instance(Owner),
}

/// Which app instances are running.
pub trait Instances {
    /// Whether `owner` is the running instance of its slot in the current VM
    /// epoch. A stopped instance, an instance that a new one has replaced and
    /// an owner of an earlier epoch are not alive.
    fn alive(&self, owner: Owner) -> bool;
}

/// What one call did, for the caller's records. V1 only keeps `reconnect`.
#[derive(Copy, Clone, Debug, Default, Eq, PartialEq)]
pub struct Outcome {
    /// Transfers ended with [`EndCode::Link`].
    pub reconnect: u32,
    /// Transfers of stopped holders, ended silently and removed.
    pub stopped: u32,
}

/// End every live transfer. See the module documentation.
///
/// `ended` is increased by one as each transfer ends with [`EndCode::Link`],
/// the way [`Service::interrupt`](super::join::Service::interrupt) wants it.
/// Slot `i` is transfer index `i` for [`Net`], `holders` and `schedule`.
pub fn interrupt<'a, N: Net, const S: usize>(
    slots: &mut [Option<Transfer<'a>>; S],
    holders: &[Holder; S],
    instances: &impl Instances,
    net: &mut N,
    schedule: &mut Schedule<S>,
    ended: &mut u32,
) -> Outcome {
    let mut outcome = Outcome::default();
    for (index, (entry, holder)) in slots.iter_mut().zip(holders).enumerate() {
        let Some(transfer) = entry else { continue };
        if transfer.closed() || transfer.ended() {
            continue;
        }
        let alive = match *holder {
            Holder::System => true,
            Holder::Instance(owner) => instances.alive(owner),
        };
        if alive {
            transfer.finish(net, index, EndCode::Link, u64::from(LINK_RECONNECT));
            *ended += 1;
            outcome.reconnect += 1;
        } else {
            transfer.finish(net, index, EndCode::Stopped, 0);
            *entry = None;
            outcome.stopped += 1;
        }
        schedule.end(index);
    }
    outcome
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::net::http::legacy::{EV_END, EV_READABLE, Options, Url, end_arg};
    use crate::net::schedule::{Ready, Work};
    use crate::net::transfer::{Delivery, Eof, Fault, Io, Link, Pending, Phase, Post, Want, poll};
    use std::vec::Vec;

    const READ_STEP: usize = crate::net::transfer::READ_STEP;
    const SLOTS: usize = 4;
    const RING: usize = 512;
    const URL: &str = "https://Fixture.Test/x";
    const BODY: usize = 100;

    const OWNER_A: Owner = Owner {
        vm_epoch: 9,
        slot: 0,
        generation: 3,
    };
    const OWNER_B: Owner = Owner {
        vm_epoch: 9,
        slot: 1,
        generation: 5,
    };

    /// The N13 rule of `znl_begin`, `znl_stop_slot` and `znl_reset`.
    struct Table {
        epoch: u32,
        live: [u32; 2],
    }

    impl Table {
        fn new() -> Self {
            Self {
                epoch: 9,
                live: [3, 5],
            }
        }
    }

    impl Instances for Table {
        fn alive(&self, owner: Owner) -> bool {
            owner.vm_epoch == self.epoch
                && owner.generation != 0
                && self
                    .live
                    .get(usize::from(owner.slot))
                    .is_some_and(|g| *g == owner.generation)
        }
    }

    /// How far one peer lets its transfer get.
    #[derive(Copy, Clone, Debug, Eq, PartialEq, PartialOrd)]
    enum Stage {
        New,
        WaitLink,
        Resolving,
        Connecting,
        Handshake,
        Head,
        Body,
        Drain,
    }

    impl Stage {
        const ALL: [Self; 8] = [
            Self::New,
            Self::WaitLink,
            Self::Resolving,
            Self::Connecting,
            Self::Handshake,
            Self::Head,
            Self::Body,
            Self::Drain,
        ];

        fn phase(self) -> Phase {
            match self {
                Self::New => Phase::New,
                Self::WaitLink => Phase::WaitLink,
                Self::Resolving => Phase::Resolving,
                Self::Connecting => Phase::Connecting,
                Self::Handshake => Phase::Handshake,
                Self::Head => Phase::Head,
                Self::Body => Phase::Body,
                Self::Drain => Phase::Drain,
            }
        }
    }

    #[derive(Default)]
    struct Peer {
        dns_ready: bool,
        connect_ready: bool,
        handshake_ready: bool,
        response: Vec<u8>,
        read: usize,
        eof: bool,
        dns_started: u32,
        dns_cancelled: u32,
        connects: u32,
        closes: u32,
        writes: u32,
    }

    struct Fake {
        peers: Vec<Peer>,
    }

    impl Net for Fake {
        type Addr = [u8; 4];

        fn utc_year(&mut self) -> i32 {
            2026
        }

        fn dns_start(&mut self, slot: usize, _host: &[u8]) -> Result<(), u32> {
            self.peers[slot].dns_started += 1;
            Ok(())
        }

        fn dns_poll(&mut self, slot: usize) -> Pending<[u8; 4]> {
            if self.peers[slot].dns_ready {
                Pending::Ready([192, 0, 2, 1])
            } else {
                Pending::Waiting
            }
        }

        fn dns_cancel(&mut self, slot: usize) {
            self.peers[slot].dns_cancelled += 1;
        }

        fn connect(&mut self, slot: usize, _addr: [u8; 4], _port: u16) -> Result<(), u32> {
            self.peers[slot].connects += 1;
            Ok(())
        }

        fn connect_poll(&mut self, slot: usize) -> Pending<()> {
            if self.peers[slot].connect_ready {
                Pending::Ready(())
            } else {
                Pending::Waiting
            }
        }

        fn tls_start(&mut self, _: usize, _: &[u8], _: bool, _: i32) -> Result<(), Fault> {
            Ok(())
        }

        fn handshake(&mut self, slot: usize) -> Io {
            if self.peers[slot].handshake_ready {
                Io::Done(0)
            } else {
                Io::WouldBlock(Want::Read)
            }
        }

        fn write(&mut self, slot: usize, data: &[u8]) -> Io {
            self.peers[slot].writes += 1;
            Io::Done(data.len())
        }

        fn read(&mut self, slot: usize, out: &mut [u8]) -> Io {
            let peer = &mut self.peers[slot];
            let left = peer.response.len() - peer.read;
            if left > 0 {
                let count = left.min(out.len());
                out[..count].copy_from_slice(&peer.response[peer.read..peer.read + count]);
                peer.read += count;
                Io::Done(count)
            } else if peer.eof {
                Io::Eof(Eof::Notify)
            } else {
                Io::WouldBlock(Want::Read)
            }
        }

        fn close(&mut self, slot: usize) {
            self.peers[slot].closes += 1;
        }
    }

    impl Fake {
        /// Every started lookup and connect was released exactly once.
        fn balanced(&self, slot: usize) -> bool {
            let peer = &self.peers[slot];
            peer.closes == peer.connects
                && peer.dns_cancelled <= peer.dns_started
                && peer.closes <= 1
        }
    }

    fn response(declared: usize, sent: usize) -> Vec<u8> {
        let mut out = format!("HTTP/1.1 200 OK\r\nContent-Length: {declared}\r\n\r\n").into_bytes();
        out.extend((0..sent).map(|i| i as u8));
        out
    }

    struct Rig<'a> {
        slots: [Option<Transfer<'a>>; SLOTS],
        holders: [Holder; SLOTS],
        rings: [Option<&'a mut [u8]>; SLOTS],
        schedule: Schedule<SLOTS>,
        fake: Fake,
        link: Link,
        now: u32,
        scratch: [u8; READ_STEP],
    }

    /// What a pass posted: `(slot, kind, argument)`.
    type Posts = Vec<(usize, u16, u32)>;

    impl<'a> Rig<'a> {
        fn new(rings: &'a mut [[u8; RING]; SLOTS]) -> Self {
            let [r0, r1, r2, r3] = rings;
            Self {
                slots: [None, None, None, None],
                holders: [Holder::System; SLOTS],
                rings: [Some(r0), Some(r1), Some(r2), Some(r3)],
                schedule: Schedule::new(),
                fake: Fake {
                    peers: (0..SLOTS).map(|_| Peer::default()).collect(),
                },
                link: Link::Up,
                now: 0,
                scratch: [0; READ_STEP],
            }
        }

        fn tick(&mut self) {
            self.now = self.now.wrapping_add(10);
            poll(
                &mut self.schedule,
                &mut self.slots,
                &mut self.fake,
                self.link,
                self.now,
                &mut self.scratch,
            );
        }

        /// Open a transfer in `index` and bring it to `stage`. The other
        /// transfers keep their stage while this one moves.
        fn open(&mut self, index: usize, id: u16, holder: Holder, stage: Stage) {
            let ring = self.rings[index].take().unwrap();
            let options = Options::check(ring.len() as i32, 600_000, 600_000).unwrap();
            let system = holder == Holder::System;
            let url = Url::parse(URL).unwrap();
            self.slots[index] =
                Some(Transfer::new(id, &url, options, true, system, ring, self.now).unwrap());
            self.holders[index] = holder;
            let peer = &mut self.fake.peers[index];
            *peer = Peer::default();
            peer.dns_ready = stage > Stage::Resolving;
            peer.connect_ready = stage > Stage::Connecting;
            peer.handshake_ready = stage > Stage::Handshake;
            match stage {
                Stage::Head => {}
                Stage::Body => peer.response = response(BODY * 10, BODY),
                Stage::Drain => {
                    peer.response = response(BODY, BODY);
                    peer.eof = true;
                }
                _ => {}
            }
            // New and WaitLink are staged without a pass, because a pass with
            // the link up would move on every transfer already open. Open them
            // last.
            if stage == Stage::WaitLink {
                let now = self.now;
                let transfer = self.slots[index].as_mut().unwrap();
                assert!(!transfer.check(&mut self.fake, index, now));
            } else if stage != Stage::New {
                for _ in 0..12 {
                    self.tick();
                }
            }
            assert_eq!(self.slots[index].as_ref().unwrap().phase(), stage.phase());
        }

        fn interrupt(&mut self, table: &Table, ended: &mut u32) -> Outcome {
            interrupt(
                &mut self.slots,
                &self.holders,
                table,
                &mut self.fake,
                &mut self.schedule,
                ended,
            )
        }

        /// One delivery step for every slot, with a queue that takes
        /// everything.
        fn deliver(&mut self) -> Posts {
            self.deliver_with(Post::Ok)
        }

        fn deliver_with(&mut self, answer: Post) -> Posts {
            let mut posts = Posts::new();
            for (index, entry) in self.slots.iter_mut().enumerate() {
                let Some(transfer) = entry else { continue };
                let mut post = |kind, arg| {
                    posts.push((index, kind, arg));
                    answer
                };
                if transfer.deliver(&mut self.fake, index, &mut post) == Delivery::Forget {
                    *entry = None;
                }
            }
            posts
        }

        fn result(&self, index: usize) -> Option<(EndCode, u64)> {
            self.slots[index].as_ref().and_then(|t| t.result())
        }

        fn occupied(&self) -> usize {
            self.slots.iter().filter(|s| s.is_some()).count()
        }
    }

    macro_rules! rig {
        ($name:ident) => {
            let mut rings = [[0u8; RING]; SLOTS];
            let mut $name = Rig::new(&mut rings);
        };
    }

    const LINK_END: (EndCode, u64) = (EndCode::Link, LINK_RECONNECT as u64);

    /// V1 `test_interrupt_ends_live_transfers_once` for every phase, drain
    /// included: one ERR_LINK with LINK_RECONNECT, one END event, nothing
    /// replayed.
    #[test]
    fn every_live_phase_ends_once_with_the_reconnect_error() {
        let table = Table::new();
        for stage in Stage::ALL {
            rig!(rig);
            rig.open(0, 7, Holder::Instance(OWNER_A), stage);
            let was_occupied = rig.occupied();
            let mut ended = 0;
            let outcome = rig.interrupt(&table, &mut ended);
            assert_eq!(
                outcome,
                Outcome {
                    reconnect: 1,
                    stopped: 0
                },
                "{stage:?}"
            );
            assert_eq!(ended, 1, "{stage:?}");
            assert_eq!(rig.result(0), Some(LINK_END), "{stage:?}");
            assert_eq!(rig.occupied(), was_occupied, "{stage:?}");
            assert!(rig.fake.balanced(0), "{stage:?}");
            let t = rig.slots[0].as_ref().unwrap();
            assert_eq!((t.phase(), t.available()), (Phase::End, 0), "{stage:?}");
            let want = (0, EV_END, end_arg(7, EndCode::Link));
            assert_eq!(rig.deliver(), [want], "{stage:?}");
            assert!(rig.deliver().is_empty(), "{stage:?}");
            // A second call finds nothing to end.
            assert_eq!(rig.interrupt(&table, &mut ended), Outcome::default());
            assert_eq!(ended, 1, "{stage:?}");
            assert_eq!(rig.result(0), Some(LINK_END), "{stage:?}");
            assert!(rig.deliver().is_empty(), "{stage:?}");
            for _ in 0..3 {
                rig.tick();
            }
            assert!(rig.deliver().is_empty(), "{stage:?}");
            assert!(rig.fake.balanced(0), "{stage:?}");
        }
    }

    /// V1 `test_interrupt_stopped_owner_is_silent`: a stopped owner's
    /// transfer ends with no event and its slot is emptied.
    #[test]
    fn a_stopped_owner_is_ended_silently_in_every_phase() {
        let mut table = Table::new();
        table.live[0] = 0;
        for stage in Stage::ALL {
            rig!(rig);
            rig.open(0, 7, Holder::Instance(OWNER_A), stage);
            let mut ended = 0;
            let outcome = rig.interrupt(&table, &mut ended);
            assert_eq!(
                outcome,
                Outcome {
                    reconnect: 0,
                    stopped: 1
                },
                "{stage:?}"
            );
            assert_eq!(ended, 0, "{stage:?}");
            assert_eq!(rig.occupied(), 0, "{stage:?}");
            assert!(rig.fake.balanced(0), "{stage:?}");
            assert!(rig.deliver().is_empty(), "{stage:?}");
            assert_eq!(rig.interrupt(&table, &mut ended), Outcome::default());
        }
    }

    /// A stopped owner with a READABLE event not yet posted gets none.
    #[test]
    fn a_stopped_owner_posts_no_readable_event() {
        let mut table = Table::new();
        rig!(rig);
        rig.open(0, 7, Holder::Instance(OWNER_A), Stage::Body);
        assert!(rig.slots[0].as_ref().unwrap().available() > 0);
        table.live[0] = 4;
        let mut ended = 0;
        rig.interrupt(&table, &mut ended);
        assert!(rig.deliver().is_empty());
        assert_eq!(ended, 0);
    }

    /// V1 `_interrupt` counts a transfer of system code and posts nothing
    /// for it.
    #[test]
    fn system_transfers_are_counted_and_post_nothing() {
        let table = Table::new();
        rig!(rig);
        rig.open(0, 1, Holder::System, Stage::Body);
        let mut ended = 0;
        assert_eq!(rig.interrupt(&table, &mut ended).reconnect, 1);
        assert_eq!(ended, 1);
        assert_eq!(rig.result(0), Some(LINK_END));
        assert!(rig.deliver().is_empty());
    }

    /// V1: a closed transfer is left to `poll`, an ended one keeps its
    /// result and its queued end.
    #[test]
    fn closed_and_ended_transfers_are_left_alone() {
        let table = Table::new();
        rig!(rig);
        rig.open(0, 1, Holder::Instance(OWNER_A), Stage::Body);
        rig.open(1, 2, Holder::Instance(OWNER_A), Stage::Drain);
        rig.open(2, 3, Holder::Instance(OWNER_B), Stage::Head);
        // The owner of slot 1 reads the whole body: success, END queued.
        let mut sink = [0u8; BODY * 2];
        assert_eq!(
            rig.slots[1].as_mut().unwrap().read_into(&mut sink),
            Some(BODY)
        );
        rig.tick();
        assert_eq!(rig.result(1).map(|r| r.0), Some(EndCode::Ok));
        // The third ends early: the peer closes before a head.
        rig.fake.peers[2].eof = true;
        rig.tick();
        let before = rig.result(2);
        assert_eq!(before.map(|r| r.0), Some(EndCode::Truncated));
        rig.slots[0].as_mut().unwrap().close();

        let mut ended = 0;
        assert_eq!(rig.interrupt(&table, &mut ended), Outcome::default());
        assert_eq!(ended, 0);
        assert!(!rig.slots[0].as_ref().unwrap().ended());
        assert_eq!(rig.result(1).map(|r| r.0), Some(EndCode::Ok));
        assert_eq!(rig.result(2), before);
        let posts = rig.deliver();
        assert_eq!(
            posts,
            [
                (1, EV_END, end_arg(2, EndCode::Ok)),
                (2, EV_END, end_arg(3, EndCode::Truncated))
            ]
        );
        // The next pass cancels the closed one, silently.
        rig.tick();
        assert!(rig.slots[0].is_none());
        assert!(rig.deliver().is_empty());
    }

    /// Live owners, a stopped one, system code and a closed transfer
    /// together. The transfer count changes only by the stopped one.
    #[test]
    fn counts_and_slots_of_a_mixed_table() {
        let mut table = Table::new();
        rig!(rig);
        rig.open(0, 10, Holder::Instance(OWNER_A), Stage::Body);
        rig.open(1, 11, Holder::Instance(OWNER_B), Stage::Connecting);
        rig.open(2, 12, Holder::System, Stage::Resolving);
        rig.open(3, 13, Holder::Instance(OWNER_B), Stage::Handshake);
        rig.slots[3].as_mut().unwrap().close();
        table.live[1] = 0;
        let mut ended = 40;
        let outcome = rig.interrupt(&table, &mut ended);
        assert_eq!(
            outcome,
            Outcome {
                reconnect: 2,
                stopped: 1
            }
        );
        assert_eq!(ended, 42);
        assert_eq!(
            [0, 1, 2, 3].map(|i| rig.slots[i].is_some()),
            [true, false, true, true]
        );
        assert_eq!(rig.result(0), Some(LINK_END));
        assert_eq!(rig.result(2), Some(LINK_END));
        assert_eq!(rig.result(3), None);
        // The closed transfer still holds its stream until `poll` cancels it.
        for slot in 0..3 {
            assert!(rig.fake.balanced(slot), "{slot}");
        }
        assert_eq!(rig.fake.peers[3].closes, 0);
        rig.tick();
        assert!(rig.slots[3].is_none());
        assert!(rig.fake.balanced(3));
        assert_eq!(rig.deliver(), [(0, EV_END, end_arg(10, EndCode::Link))]);
    }

    /// Duplicate owners: two transfers of one instance each end once, with
    /// their own IDs. Per transfer, as V1.
    #[test]
    fn two_transfers_of_one_owner_each_get_one_error() {
        let table = Table::new();
        rig!(rig);
        rig.open(0, 20, Holder::Instance(OWNER_A), Stage::Body);
        rig.open(1, 21, Holder::Instance(OWNER_A), Stage::Connecting);
        let mut ended = 0;
        assert_eq!(rig.interrupt(&table, &mut ended).reconnect, 2);
        assert_eq!(ended, 2);
        assert_eq!(
            rig.deliver(),
            [
                (0, EV_END, end_arg(20, EndCode::Link)),
                (1, EV_END, end_arg(21, EndCode::Link))
            ]
        );
        assert!(rig.deliver().is_empty());
        assert_eq!(rig.interrupt(&table, &mut ended), Outcome::default());
        assert_eq!(ended, 2);
    }

    /// A new instance in the same slot has a new generation. The old
    /// instance's transfer ends silently while the new one's ends with the
    /// reconnect error. An owner of an earlier VM epoch is stopped too.
    #[test]
    fn generation_reuse_and_earlier_epochs_are_stopped() {
        let mut table = Table::new();
        let old = Owner {
            generation: 2,
            ..OWNER_A
        };
        let new = Owner {
            generation: 3,
            ..OWNER_A
        };
        let other_vm = Owner {
            vm_epoch: 8,
            ..OWNER_B
        };
        rig!(rig);
        rig.open(0, 30, Holder::Instance(old), Stage::Body);
        rig.open(1, 31, Holder::Instance(new), Stage::Body);
        rig.open(2, 32, Holder::Instance(other_vm), Stage::Body);
        rig.open(3, 33, Holder::Instance(OWNER_B), Stage::Body);
        let mut ended = 0;
        let outcome = rig.interrupt(&table, &mut ended);
        assert_eq!(
            outcome,
            Outcome {
                reconnect: 2,
                stopped: 2
            }
        );
        assert_eq!(
            [0, 1, 2, 3].map(|i| rig.slots[i].is_some()),
            [false, true, false, true]
        );
        assert_eq!(
            rig.deliver(),
            [
                (1, EV_END, end_arg(31, EndCode::Link)),
                (3, EV_END, end_arg(33, EndCode::Link))
            ]
        );
        // Generation zero never runs.
        table.live[0] = 0;
        let zero = Owner {
            generation: 0,
            ..OWNER_A
        };
        assert!(!table.alive(zero));
    }

    /// V1 `test_end_waits_for_drain_and_survives_full_queue` for the reconnect
    /// end: a full queue retries and the end is delivered once.
    #[test]
    fn a_full_queue_retries_without_double_delivery() {
        let table = Table::new();
        rig!(rig);
        rig.open(0, 40, Holder::Instance(OWNER_A), Stage::Drain);
        let mut ended = 0;
        rig.interrupt(&table, &mut ended);
        let want = (0, EV_END, end_arg(40, EndCode::Link));
        assert_eq!(rig.deliver_with(Post::Full), [want]);
        assert_eq!(rig.deliver_with(Post::Full), [want]);
        assert_eq!(rig.deliver(), [want]);
        assert!(rig.deliver().is_empty());
        // A second call, after the retries, adds nothing.
        assert_eq!(rig.interrupt(&table, &mut ended), Outcome::default());
        assert!(rig.deliver().is_empty());
        assert_eq!(ended, 1);
    }

    /// An owner that stops after its end was queued but before it was posted
    /// has the slot forgotten by the stale post. No second error.
    #[test]
    fn an_owner_that_stops_before_the_post_is_forgotten() {
        let mut table = Table::new();
        rig!(rig);
        rig.open(0, 50, Holder::Instance(OWNER_A), Stage::Body);
        let mut ended = 0;
        rig.interrupt(&table, &mut ended);
        table.live[0] = 0;
        assert_eq!(rig.interrupt(&table, &mut ended), Outcome::default());
        assert_eq!(rig.deliver_with(Post::Stale).len(), 1);
        assert_eq!(rig.occupied(), 0);
        assert_eq!(ended, 1);
    }

    /// A transfer that has data waiting posts READABLE before the call. After
    /// it, the bytes are gone and only the END is posted.
    #[test]
    fn unread_bytes_are_dropped_and_not_announced() {
        let table = Table::new();
        rig!(rig);
        rig.open(0, 60, Holder::Instance(OWNER_A), Stage::Body);
        let mut ended = 0;
        rig.interrupt(&table, &mut ended);
        let posts = rig.deliver();
        assert!(posts.iter().all(|p| p.1 != EV_READABLE));
        assert_eq!(posts.len(), 1);
        let mut sink = [0u8; 8];
        assert_eq!(rig.slots[0].as_mut().unwrap().read_into(&mut sink), Some(0));
    }

    /// The ended indices leave the rest of a suspended pass.
    #[test]
    fn a_suspended_pass_skips_what_the_call_ended() {
        let table = Table::new();
        rig!(rig);
        rig.open(0, 70, Holder::Instance(OWNER_A), Stage::Body);
        rig.open(1, 71, Holder::Instance(OWNER_B), Stage::Body);
        rig.open(2, 72, Holder::System, Stage::Body);
        rig.schedule.begin(Ready {
            active: 0b0111,
            ..Ready::default()
        });
        let mut ended = 0;
        let mut t = Table::new();
        t.live[1] = 0;
        rig.interrupt(&t, &mut ended);
        let mut left = Vec::new();
        while let Some(work) = rig.schedule.next() {
            left.push(work);
        }
        assert!(left.is_empty(), "{left:?}");
        // Without the schedule duty the ended indices would come back.
        let mut again = Schedule::<SLOTS>::new();
        again.begin(Ready {
            active: 0b0111,
            ..Ready::default()
        });
        assert!(matches!(again.next(), Some(Work::Deadline(_))));
        let _ = table;
    }

    /// The counter only goes up, so a caller that starts at a value keeps it,
    /// and it matches the ends of this call alone.
    #[test]
    fn the_count_adds_to_the_value_passed_in() {
        let table = Table::new();
        rig!(rig);
        rig.open(0, 80, Holder::Instance(OWNER_A), Stage::WaitLink);
        let mut ended = u32::MAX - 1;
        rig.interrupt(&table, &mut ended);
        assert_eq!(ended, u32::MAX);
    }

    /// The detail of the error is the V1 constant, not a transfer number.
    #[test]
    fn the_detail_is_link_reconnect() {
        assert_eq!(LINK_RECONNECT, 5);
        let table = Table::new();
        rig!(rig);
        rig.open(0, 90, Holder::Instance(OWNER_A), Stage::Head);
        let mut ended = 0;
        rig.interrupt(&table, &mut ended);
        assert_eq!(rig.result(0), Some((EndCode::Link, 5)));
    }

    /// An empty table, and a table of ended transfers only, change nothing.
    #[test]
    fn an_empty_table_is_a_no_op() {
        let table = Table::new();
        rig!(rig);
        let mut ended = 0;
        assert_eq!(rig.interrupt(&table, &mut ended), Outcome::default());
        assert_eq!(ended, 0);
    }
}
