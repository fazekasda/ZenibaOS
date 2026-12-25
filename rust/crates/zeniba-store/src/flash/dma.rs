//! The DMA admission rule of `docs/storage.md`: no DMA channel may touch the
//! flash, the PSRAM or the flash interface while the flash is out of XIP mode.
//!
//! The rule reads the registers and writes nothing. It relies on one rule of
//! ownership: the DMA master cannot write the DMA registers
//! (`ACCESSCTRL_DMA`), so with both cores held only a channel's own transfers
//! and chains can change a channel.
//!
//! V1's rule also counts the runs that chaining can give a channel. No driver
//! of this image chains channels, so a channel that names another one in
//! `CHAIN_TO` is refused outright, which is stricter.
//!
//! Register fields and the address map: `hardware/regs/dma.h` and
//! `addressmap.h` of the Pico SDK.

pub const CHANNELS: usize = 16;

/// The registers of one channel that the rule reads.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Register {
    /// `AL1_CTRL`, the alias of `CTRL_TRIG` that triggers nothing.
    Ctrl,
    TransCount,
    ReadAddr,
    WriteAddr,
    /// `DBG_TCR`, the count that the next trigger loads.
    Reload,
}

/// Why the rule refuses. The order is that of V1's failures table.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Reason {
    /// A busy channel can reach a protected region.
    Busy,
    /// A channel chains to another one.
    Chained,
    /// A busy channel writes into the DMA registers.
    Reprogram,
    /// The DMA master may write the DMA registers.
    Unguarded,
}

/// The number of [`Reason`]s.
pub const REASONS: usize = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Refusal {
    pub reason: Reason,
    /// One bit for each channel that broke the rule. 0 if none did.
    pub channels: u16,
}

pub const CTRL_EN: u32 = 1 << 0;
pub const CTRL_DATA_SIZE_LSB: u32 = 2;
pub const CTRL_INCR_READ: u32 = 1 << 4;
pub const CTRL_INCR_READ_REV: u32 = 1 << 5;
pub const CTRL_INCR_WRITE: u32 = 1 << 6;
pub const CTRL_INCR_WRITE_REV: u32 = 1 << 7;
pub const CTRL_RING_SIZE_LSB: u32 = 8;
pub const CTRL_RING_SEL: u32 = 1 << 12;
pub const CTRL_CHAIN_LSB: u32 = 13;
pub const CTRL_BUSY: u32 = 1 << 26;
pub const COUNT_MASK: u32 = 0x0fff_ffff;
/// `TRANS_COUNT.MODE`: 0 is a normal run, 1 restarts itself, 15 never ends.
pub const MODE_LSB: u32 = 28;

/// Ranges as `[start, end)`.
type Region = (u64, u64);

/// The XIP and PSRAM windows with all their aliases, the XIP stream FIFOs,
/// the QMI (a read of `DIRECT_RX` takes a byte from it), XIP control and the
/// QSPI pad and IO banks.
const PROTECTED: [Region; 6] = [
    (0x1000_0000, 0x2000_0000),
    (0x5050_0000, 0x5060_0000),
    (0x4003_0000, 0x4003_8000),
    (0x4004_0000, 0x4004_8000),
    (0x400c_8000, 0x400d_0000),
    (0x400d_0000, 0x400d_8000),
];
/// The DMA register block.
const DMA_BLOCK: Region = (0x5000_0000, 0x5010_0000);
const ALL: Region = (0, 1 << 32);

/// What one side of a channel, at `addr`, can touch in `beats` more
/// transfers. `None` for beats is unbounded.
fn span(addr: u32, incr: bool, rev: bool, ring: u32, size: u32, beats: Option<u32>) -> Region {
    let addr = u64::from(addr);
    let size = u64::from(size);
    // `INCR` steps up, with `REV` down. `REV` alone is the double stride of
    // the RP2350. Neither is a fixed address.
    let stride = match (incr, rev) {
        (false, false) => 0,
        (true, _) => size,
        (false, true) => 2 * size,
    };
    if stride == 0 || beats == Some(1) {
        return clamp(addr, addr + size);
    }
    if ring != 0 {
        // Only the low `ring` bits of the address change.
        let window = 1u64 << ring;
        let start = addr & !(window - 1);
        return clamp(start, start + window + size - 1);
    }
    let Some(beats) = beats else {
        return ALL;
    };
    // Below 2^28 transfers of at most 8 bytes: no overflow.
    let reach = u64::from(beats.saturating_sub(1)) * stride;
    if incr && rev {
        return match addr.checked_sub(reach) {
            Some(start) => clamp(start, addr + size),
            None => ALL,
        };
    }
    clamp(addr, addr + reach + size)
}

/// A range that passes the top of the address space covers all of it.
fn clamp(start: u64, end: u64) -> Region {
    if end > ALL.1 { ALL } else { (start, end) }
}

fn hits(span: Region, region: Region) -> bool {
    span.0 < region.1 && span.1 > region.0
}

fn protected(span: Region) -> bool {
    PROTECTED.into_iter().any(|region| hits(span, region))
}

/// What one channel does to the rule. `None`: it cannot reach anything.
fn channel(read: &mut impl FnMut(Register) -> u32, number: usize) -> Option<Reason> {
    let ctrl = read(Register::Ctrl);
    if ctrl & CTRL_EN == 0 {
        // Paused or idle, and blind to triggers.
        return None;
    }
    if ((ctrl >> CTRL_CHAIN_LSB) & 0xf) as usize != number {
        return Some(Reason::Chained);
    }
    if ctrl & CTRL_BUSY == 0 {
        // Nothing but the CPU can start it, and the CPU is held.
        return None;
    }
    // The count before the addresses: transfers made in between only shorten
    // what is left from the address read afterwards.
    let count = read(Register::TransCount);
    let read_addr = read(Register::ReadAddr);
    let write_addr = read(Register::WriteAddr);
    let reload = read(Register::Reload);
    // A mode other than normal restarts the channel or never ends. A count of
    // 0 on a busy channel is the transfer in flight.
    let beats =
        (count >> MODE_LSB == 0 && reload >> MODE_LSB == 0).then(|| (count & COUNT_MASK).max(1));
    let size = 1u32 << ((ctrl >> CTRL_DATA_SIZE_LSB) & 3);
    let ring = (ctrl >> CTRL_RING_SIZE_LSB) & 0xf;
    let ring_write = ctrl & CTRL_RING_SEL != 0;
    let from = span(
        read_addr,
        ctrl & CTRL_INCR_READ != 0,
        ctrl & CTRL_INCR_READ_REV != 0,
        if ring_write { 0 } else { ring },
        size,
        beats,
    );
    let to = span(
        write_addr,
        ctrl & CTRL_INCR_WRITE != 0,
        ctrl & CTRL_INCR_WRITE_REV != 0,
        if ring_write { ring } else { 0 },
        size,
        beats,
    );
    if hits(to, DMA_BLOCK) {
        Some(Reason::Reprogram)
    } else if protected(from) || protected(to) {
        Some(Reason::Busy)
    } else {
        None
    }
}

/// The verdict on the registers as `read` gives them. `guarded` is read back
/// from `ACCESSCTRL` first: without the guard a channel could rewrite others
/// between the reads, so nothing else is looked at.
pub fn check(guarded: bool, mut read: impl FnMut(usize, Register) -> u32) -> Result<(), Refusal> {
    if !guarded {
        return Err(Refusal {
            reason: Reason::Unguarded,
            channels: 0,
        });
    }
    let mut broken = [0u16; REASONS];
    for number in 0..CHANNELS {
        let found = channel(&mut |register| read(number, register), number);
        if let Some(mask) = found.and_then(|reason| broken.get_mut(reason as usize)) {
            *mask |= 1 << number;
        }
    }
    // The gravest reason first.
    for reason in [Reason::Reprogram, Reason::Chained, Reason::Busy] {
        if let Some(&channels) = broken.get(reason as usize)
            && channels != 0
        {
            return Err(Refusal { reason, channels });
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const SRAM: u32 = 0x2000_0000;
    const PIO_TXF: u32 = 0x5030_0010;
    const FLASH: u32 = 0x1000_0000;
    const PSRAM: u32 = 0x1100_0000;
    const QMI_DIRECT_RX: u32 = 0x400d_0008;
    const EN: u32 = CTRL_EN;
    const BUSY: u32 = CTRL_BUSY;
    const SIZE32: u32 = 2 << CTRL_DATA_SIZE_LSB;
    const R: u32 = CTRL_INCR_READ;
    const W: u32 = CTRL_INCR_WRITE;
    const RREV: u32 = CTRL_INCR_READ_REV;
    const ENDLESS: u32 = 0xf << MODE_LSB;

    /// `[ctrl, read, write, count, reload]` of channel 4, chained to itself
    /// unless `ctrl` says otherwise. All other channels are reset.
    fn one([ctrl, from, to, count, reload]: [u32; 5]) -> Result<(), Reason> {
        let ctrl = if ctrl & (0xf << CTRL_CHAIN_LSB) == 0 {
            ctrl | 4 << CTRL_CHAIN_LSB
        } else {
            ctrl
        };
        check(true, |number, register| {
            if number != 4 {
                return 0;
            }
            match register {
                Register::Ctrl => ctrl,
                Register::ReadAddr => from,
                Register::WriteAddr => to,
                Register::TransCount => count,
                Register::Reload => reload,
            }
        })
        .map_err(|refusal| {
            assert_eq!(refusal.channels, 1 << 4);
            refusal.reason
        })
    }

    #[test]
    fn display_and_radio_transfers_and_idle_channels_are_admitted() {
        assert_eq!(check(true, |_, _| 0), Ok(()));
        assert_eq!(one([EN | BUSY | R, SRAM, PIO_TXF, 640, 640]), Ok(()));
        assert_eq!(
            one([EN | BUSY | SIZE32 | W, PIO_TXF, SRAM + 0x1000, 128, 128]),
            Ok(())
        );
        // Idle, pointing at a command in flash or at PSRAM.
        assert_eq!(one([EN | R, FLASH + 12, PIO_TXF, 0, 20]), Ok(()));
        assert_eq!(one([EN | R, PSRAM, PIO_TXF, 0, 512]), Ok(()));
        // Paused: disabled, whatever it points at.
        assert_eq!(one([BUSY | R, FLASH, PIO_TXF, 4, 4]), Ok(()));
    }

    #[test]
    fn busy_channels_on_protected_regions_are_refused() {
        let busy = Err(Reason::Busy);
        assert_eq!(one([EN | BUSY, FLASH, PIO_TXF, 4, 4]), busy);
        assert_eq!(one([EN | BUSY | W, SRAM, PSRAM, 4, 4]), busy);
        assert_eq!(one([EN | BUSY, 0x5050_0000, SRAM, 4, 4]), busy);
        assert_eq!(one([EN | BUSY, 0x1fff_ffff, PIO_TXF, 1, 1]), busy);
        assert_eq!(one([EN | BUSY | R, SRAM, 0x0fff_ffff, 1, 1]), Ok(()));
        // A read of DIRECT_RX takes what the boot ROM reads from the flash.
        assert_eq!(
            one([EN | BUSY | SIZE32 | W, QMI_DIRECT_RX, SRAM, 8, 8]),
            busy
        );
        assert_eq!(one([EN | SIZE32 | W, QMI_DIRECT_RX, SRAM, 0, 8]), Ok(()));
        for register in [0x400d_0004, 0x4004_0004, 0x400c_8000, 0x4003_0010] {
            assert_eq!(one([EN | BUSY, SRAM, register, 1, 1]), busy);
        }
    }

    #[test]
    fn a_transfer_about_to_step_into_a_protected_region_is_refused() {
        let busy = Err(Reason::Busy);
        assert_eq!(
            one([EN | BUSY | SIZE32 | R, SRAM, PIO_TXF, 0x100, 0]),
            Ok(())
        );
        // Down from the start of SRAM: 16 words reach XIP, 5 do not.
        assert_eq!(
            one([EN | BUSY | SIZE32 | R | RREV, SRAM + 0x10, PIO_TXF, 0x10, 0]),
            busy
        );
        assert_eq!(
            one([EN | BUSY | SIZE32 | R | RREV, SRAM + 0x10, PIO_TXF, 5, 0]),
            Ok(())
        );
        // The double stride: 3 words of 8 bytes down from 0x2000_0004 is not
        // a step down, so it goes up and stays in SRAM.
        assert_eq!(
            one([EN | BUSY | SIZE32 | RREV, SRAM + 4, PIO_TXF, 3, 0]),
            Ok(())
        );
        // Up from just below XIP with the double stride: reaches XIP.
        assert_eq!(
            one([EN | BUSY | SIZE32 | RREV, 0x0fff_fffc, PIO_TXF, 2, 0]),
            busy
        );
        // Wrapping past the top of the address space covers everything.
        assert_eq!(
            one([EN | BUSY | SIZE32 | W, PIO_TXF, 0xffff_fff0, 0x10, 0]),
            Err(Reason::Reprogram)
        );
    }

    #[test]
    fn endless_and_self_restarting_runs_are_bounded_only_by_a_ring() {
        let busy = Err(Reason::Busy);
        assert_eq!(one([EN | BUSY | R, SRAM, PIO_TXF, ENDLESS | 1, 1]), busy);
        assert_eq!(
            one([EN | BUSY | R, SRAM, PIO_TXF, 1, 1 << MODE_LSB | 1]),
            busy
        );
        // Between fixed addresses it goes nowhere.
        assert_eq!(
            one([EN | BUSY, PIO_TXF + 0x20, PIO_TXF, ENDLESS | 1, 1]),
            Ok(())
        );
        // A ring keeps the moving side in its window.
        let ring = 8 << CTRL_RING_SIZE_LSB;
        assert_eq!(
            one([EN | BUSY | R | ring, SRAM + 0x40, PIO_TXF, ENDLESS | 1, 1]),
            Ok(())
        );
        // The other side of the ring is unbounded.
        assert!(one([EN | BUSY | R | W | ring, SRAM, SRAM, ENDLESS | 1, 1]).is_err());
    }

    #[test]
    fn with_ring_sel_the_ring_bounds_the_write_side() {
        let ring = 8 << CTRL_RING_SIZE_LSB;
        let endless = |ctrl, from, to| one([EN | BUSY | ctrl, from, to, ENDLESS | 1, 1]);
        let fifo = PIO_TXF + 0x20;
        assert_eq!(endless(W | ring | CTRL_RING_SEL, fifo, SRAM + 0x40), Ok(()));
        // Without it the write side runs on, into the DMA registers too.
        assert_eq!(endless(W | ring, fifo, SRAM + 0x40), Err(Reason::Reprogram));
        // The window itself may lie in a protected region.
        assert_eq!(
            endless(W | ring | CTRL_RING_SEL, fifo, PSRAM),
            Err(Reason::Busy)
        );
        // Then the read side is the unbounded one.
        assert!(endless(R | W | ring | CTRL_RING_SEL, SRAM, SRAM).is_err());
    }

    #[test]
    fn chains_and_writes_to_the_dma_registers_are_refused() {
        // Busy or idle, a chain to another channel is refused.
        for busy in [0, BUSY] {
            let chained = [EN | busy | 5 << CTRL_CHAIN_LSB, SRAM, PIO_TXF, 4, 4];
            assert_eq!(one(chained), Err(Reason::Chained));
        }
        // A disabled channel never completes, so it never chains.
        assert_eq!(one([5 << CTRL_CHAIN_LSB, SRAM, PIO_TXF, 4, 4]), Ok(()));
        for register in [0x5000_003c, 0x5000_0450, 0x5000_0000] {
            let writer = [EN | BUSY | SIZE32, SRAM, register, 4, 4];
            assert_eq!(one(writer), Err(Reason::Reprogram));
            // Idle and unchained it cannot move.
            assert_eq!(one([EN | SIZE32, SRAM, register, 0, 4]), Ok(()));
        }
    }

    #[test]
    fn without_the_guard_nothing_is_read() {
        let mut reads = 0;
        let refusal = check(false, |_, _| {
            reads += 1;
            0
        });
        assert_eq!(
            refusal.map_err(|r| (r.reason, r.channels)),
            Err((Reason::Unguarded, 0))
        );
        assert_eq!(reads, 0);
    }

    #[test]
    fn the_count_is_read_before_the_addresses() {
        let mut order = [None; 5];
        let mut reads = 0;
        let _ = check(true, |number, register| {
            if number == 0 {
                if let Some(place) = order.get_mut(reads) {
                    *place = Some(register);
                }
                reads += 1;
            }
            EN | BUSY
        });
        use Register::*;
        assert_eq!(
            order,
            [Ctrl, TransCount, ReadAddr, WriteAddr, Reload].map(Some)
        );
    }
}
