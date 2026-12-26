//! The flash service of the badge: the port of [`zeniba_store::flash`] to the
//! chip, and the lock in front of it. It is the only code that erases or
//! programs flash. Nothing else may call Embassy's flash routines.
//!
//! Writes come from tasks on core 0. A change runs one unit at a time and gives
//! way between units, so other tasks of the executor wait for one unit at the
//! longest. A caller that waits for another change waits for one sector of it.
//!
//! # Blocking callers
//!
//! The filesystems are not async, so they use [`Flash::write_blocking`] and its
//! two siblings. The rule for them, and for every caller of the filesystems:
//! only thread code on core 0 changes the flash, never an interrupt executor,
//! an interrupt handler or core 1. Reads take no lock.
//!
//! A future that is dropped before it ends leaves the sector in progress erased
//! or partly written, as a power cut would.
//!
//! Every change is refused with [`Error::Context`] in a build with debug
//! assertions, which stands in for a build without optimisation, and when the
//! ROM could not be kept off the PSRAM. See `rom`.

mod rom;

use core::future::poll_fn;
use core::task::Poll;

use cortex_m::peripheral::SCB;
use cortex_m::peripheral::scb::VectActive;
use embassy_rp::multicore::{CoreId, current_core};
use embassy_rp::peripherals::{CORE1, FLASH};
use embassy_rp::{Peri, pac};
use embassy_sync::blocking_mutex::raw::CriticalSectionRawMutex;
use embassy_sync::mutex::{Mutex, MutexGuard};
use embassy_time::{Duration, Instant, with_timeout};
use static_cell::ConstStaticCell;
use zeniba_store::flash::dma::{self, Reason, Refusal, Register};
use zeniba_store::flash::{
    Client, Error, FLASH_BYTES, Job, PAGE, Part, Port, Progress, Ran, SECTOR, Service, Stats,
    Timeout, Unit, layout,
};

use crate::watchdog::{self, Party};
use crate::{buttons, core1, fault, mpu};

/// Longest wait for another caller's sector.
const LOCK_WAIT: Duration = Duration::from_secs(2);
/// The flash, uncached and without address translation, so at the offsets that
/// the ROM's erase and program use (RP2350 data sheet, address map).
const UNCACHED: usize = 0x1c00_0000;
/// The 520 KB of SRAM.
const SRAM: core::ops::Range<usize> = 0x2000_0000..0x2008_2000;

/// `ACCESSCTRL_DMA`: the bit that lets the DMA master write the DMA registers,
/// and the password of every write (`accessctrl.h`, `platform_defs.h`).
const DMA_MASTER: u32 = 1 << 6;
const PASSWORD: u32 = 0xacce_0000;

/// Why a change failed and how far it got.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Failed {
    pub error: Error,
    /// Bytes from the start that are written and read back.
    pub done: u32,
    /// Whether the sector after them was erased or partly programmed.
    pub touched: bool,
}

/// The service as the filesystems use it: each call returns when its change is
/// done, or at once with [`Error::Busy`]. Thread code on core 0 only.
pub struct Blocking {
    flash: &'static Flash,
    /// The watchdog party of the calling task.
    waits: Option<Party>,
}

impl zeniba_store::device::Flash for Blocking {
    fn read(&mut self, part: Part, offset: u32, out: &mut [u8]) -> Result<(), Error> {
        self.flash.read(part, offset, out)
    }

    fn program(&mut self, part: Part, offset: u32, data: &[u8]) -> Result<(), Error> {
        self.flash
            .program_blocking(part, offset, data, self.waits)
            .map_err(|failed| failed.error)
    }

    fn erase(&mut self, part: Part, offset: u32, len: u32) -> Result<(), Error> {
        self.flash
            .erase_blocking(part, offset, len, self.waits)
            .map_err(|failed| failed.error)
    }

    fn write(&mut self, part: Part, offset: u32, data: &[u8]) -> Result<(), Error> {
        self.flash
            .write_blocking(part, offset, data, self.waits)
            .map_err(|failed| failed.error)
    }

    fn beat(&mut self) {
        if let Some(party) = self.waits {
            watchdog::beat(party);
        }
    }
}

/// The chip's side of the service.
#[derive(Clone, Copy)]
struct Chip {
    /// The vector table of a masked section.
    vectors: u32,
    /// Whether this image on this chip may change the flash at all.
    changes: bool,
}

pub struct Flash {
    service: Mutex<CriticalSectionRawMutex, Service<'static>>,
    chip: Chip,
    cs1_hidden: bool,
}

/// Holds the service's sector buffer, so it lies in SRAM.
static FLASH_SERVICE: ConstStaticCell<Flash> = ConstStaticCell::new(Flash {
    service: Mutex::new(Service::new()),
    chip: Chip {
        vectors: 0,
        changes: false,
    },
    cs1_hidden: false,
});

/// Takes the DMA master's access to the DMA registers away, keeps the ROM off
/// the PSRAM and makes the service. Early in `main`, on core 0, before anything
/// uses DMA. It can be called once, because it takes the peripheral.
///
/// `_core1` shows that core 1 has not been started.
pub fn init(_flash: Peri<'static, FLASH>, _core1: &Peri<'static, CORE1>) -> &'static Flash {
    // The rule of `zeniba_store::flash::dma` needs that only the CPU writes the
    // DMA registers. Embassy's drivers set up their channels from the CPU and
    // never point one at them. `LOCK.DMA` is set from reset, so no channel can
    // undo this.
    let guard = pac::ACCESSCTRL.dma();
    let value = guard.read().0 & 0xff;
    guard.write_value(pac::accessctrl::regs::Access(
        PASSWORD | (value & !DMA_MASTER),
    ));
    let flash = FLASH_SERVICE.take();
    flash.chip.vectors = fault::flash_vectors();
    flash.cs1_hidden = rom::hide_cs1_from_rom();
    // Without optimisation the register accessors are calls into flash, which
    // the masked section and core 1's handler cannot make. `debug_assertions`
    // stands in for it.
    flash.chip.changes = flash.cs1_hidden && !cfg!(debug_assertions);
    flash
}

/// `waits` in each change names the watchdog party of the task that waits for
/// it, if it has one. The service beats that party after each unit, so that a
/// long change does not count as its stall.
impl Flash {
    /// Whether the boot ROM could be kept off the PSRAM. If not, every change
    /// is refused.
    pub fn cs1_hidden(&self) -> bool {
        self.cs1_hidden
    }

    /// Replaces whole sectors.
    pub async fn write(
        &self,
        part: Part,
        offset: u32,
        src: &[u8],
        waits: Option<Party>,
    ) -> Result<(), Failed> {
        self.run(waits, |service, chip| {
            service.write(chip, part, offset, src)
        })
        .await
    }

    /// Erases whole sectors.
    pub async fn erase(
        &self,
        part: Part,
        offset: u32,
        len: u32,
        waits: Option<Party>,
    ) -> Result<(), Failed> {
        self.run(waits, |service, chip| {
            service.erase(chip, part, offset, len)
        })
        .await
    }

    /// Programs whole erased pages.
    pub async fn program(
        &self,
        part: Part,
        offset: u32,
        src: &[u8],
        waits: Option<Party>,
    ) -> Result<(), Failed> {
        self.run(waits, |service, chip| {
            service.program(chip, part, offset, src)
        })
        .await
    }

    /// [`Flash::write`] for a caller that cannot yield, see
    /// [`Flash::run_blocking`].
    pub fn write_blocking(
        &self,
        part: Part,
        offset: u32,
        src: &[u8],
        waits: Option<Party>,
    ) -> Result<(), Failed> {
        self.run_blocking(waits, |service, chip| {
            service.write(chip, part, offset, src)
        })
    }

    /// [`Flash::erase`] for a caller that cannot yield, see
    /// [`Flash::run_blocking`].
    pub fn erase_blocking(
        &self,
        part: Part,
        offset: u32,
        len: u32,
        waits: Option<Party>,
    ) -> Result<(), Failed> {
        self.run_blocking(waits, |service, chip| {
            service.erase(chip, part, offset, len)
        })
    }

    /// [`Flash::program`] for a caller that cannot yield, see
    /// [`Flash::run_blocking`].
    pub fn program_blocking(
        &self,
        part: Part,
        offset: u32,
        src: &[u8],
        waits: Option<Party>,
    ) -> Result<(), Failed> {
        self.run_blocking(waits, |service, chip| {
            service.program(chip, part, offset, src)
        })
    }

    /// A whole change without a point where the executor runs another task.
    /// Interrupts are on between the units, so interrupt executors and drivers
    /// go on. It never waits for the lock: whoever holds it across a yield is a
    /// task of this executor and cannot go on while this call runs. A held
    /// lock is therefore [`Error::Busy`] at once.
    fn run_blocking<'a>(
        &self,
        waits: Option<Party>,
        start: impl FnOnce(&mut Service<'static>, &Chip) -> Result<Job<'a>, Error>,
    ) -> Result<(), Failed> {
        let mut chip = self.chip;
        let mut service = self.service.try_lock().map_err(|_| Failed {
            error: Error::Busy,
            done: 0,
            touched: false,
        })?;
        let mut job = start(&mut service, &chip).map_err(|error| Failed {
            error,
            done: 0,
            touched: false,
        })?;
        loop {
            let progress = service.step(&mut job, &mut chip).map_err(|error| Failed {
                error,
                done: job.done(),
                touched: job.touched(),
            })?;
            if let Some(party) = waits {
                watchdog::beat(party);
            }
            if progress == Progress::Done {
                return Ok(());
            }
        }
    }

    /// The service for the filesystems, see [`Blocking`].
    pub fn blocking(&'static self, waits: Option<Party>) -> Blocking {
        Blocking { flash: self, waits }
    }

    /// Reads from a partition. Takes no lock: between two units the flash can
    /// be read, and during one nothing runs that could ask.
    pub fn read(&self, part: Part, offset: u32, out: &mut [u8]) -> Result<(), Error> {
        let len = u32::try_from(out.len()).map_err(|_| Error::Range)?;
        let at = part.locate(offset, len, 1)?;
        let mut chip = self.chip;
        chip.read(at, out);
        Ok(())
    }

    /// Adds a driver whose DMA reads or writes flash or PSRAM.
    pub async fn register(&self, client: &'static dyn Client) -> Result<(), Error> {
        self.lock().await?.register(client)
    }

    pub async fn stats(&self) -> Result<Stats, Error> {
        Ok(self.lock().await?.stats())
    }

    async fn lock(
        &self,
    ) -> Result<MutexGuard<'_, CriticalSectionRawMutex, Service<'static>>, Error> {
        with_timeout(LOCK_WAIT, self.service.lock())
            .await
            .map_err(|_| Error::Busy)
    }

    async fn run<'a>(
        &self,
        waits: Option<Party>,
        start: impl FnOnce(&mut Service<'static>, &Chip) -> Result<Job<'a>, Error>,
    ) -> Result<(), Failed> {
        let refused = |error| Failed {
            error,
            done: 0,
            touched: false,
        };
        let mut chip = self.chip;
        let mut service = self.lock().await.map_err(refused)?;
        let mut job = start(&mut service, &chip).map_err(refused)?;
        let failed = |error, job: &Job<'_>| Failed {
            error,
            done: job.done(),
            touched: job.touched(),
        };
        loop {
            let progress = service
                .step(&mut job, &mut chip)
                .map_err(|error| failed(error, &job))?;
            // A unit ran, so the caller's wait moves on. Core 1 beats for
            // itself between units.
            if let Some(party) = waits {
                watchdog::beat(party);
            }
            match progress {
                Progress::Done => return Ok(()),
                Progress::Unit => yield_now().await,
                Progress::Sector => {
                    drop(service);
                    yield_now().await;
                    service = self.lock().await.map_err(|error| failed(error, &job))?;
                }
            }
        }
    }
}

/// Lets the other tasks of this executor run.
async fn yield_now() {
    let mut yielded = false;
    poll_fn(|context| {
        if yielded {
            Poll::Ready(())
        } else {
            yielded = true;
            context.waker().wake_by_ref();
            Poll::Pending
        }
    })
    .await;
}

impl Port for Chip {
    fn now_us(&self) -> u64 {
        Instant::now().as_micros()
    }

    fn context_ok(&self) -> bool {
        self.changes
            && current_core() == CoreId::Core0
            && SCB::vect_active() == VectActive::ThreadMode
            && cortex_m::register::primask::read().is_active()
    }

    fn dma_check(&mut self) -> Result<(), Refusal> {
        // A background read of the XIP stream reads flash without a DMA busy
        // bit of its own.
        if pac::XIP_CTRL.stream_ctr().read().0 != 0 {
            return Err(Refusal {
                reason: Reason::Busy,
                channels: 0,
            });
        }
        let guarded = pac::ACCESSCTRL.dma().read().0 & DMA_MASTER == 0;
        dma::check(guarded, |number, register| {
            let channel = pac::DMA.ch(number);
            match register {
                Register::Ctrl => channel.al1_ctrl().read().0,
                Register::TransCount => channel.trans_count().read().0,
                Register::ReadAddr => channel.read_addr().read(),
                Register::WriteAddr => channel.write_addr().read(),
                Register::Reload => channel.dbg_tcr().read(),
            }
        })
    }

    fn pause_other(&mut self, deadline_us: u64) -> Result<bool, Timeout> {
        core1::park(deadline_us).map_err(|core1::Timeout| Timeout)
    }

    fn resume_other(&mut self) {
        core1::unpark();
    }

    fn unit(&mut self, unit: Unit<'_>) -> Result<Ran, Refusal> {
        let (at, len, page) = match unit {
            Unit::Erase { at } => (at, SECTOR, core::ptr::null()),
            Unit::Program { at, page } => (at, PAGE, page.as_ptr()),
        };
        // What the service has checked, once more where it costs nothing and a
        // mistake costs a wearer's files.
        let writable = layout::resolve(at, len).is_ok_and(|(part, _)| part.writable());
        let in_sram = page.is_null() || SRAM.contains(&(page as usize));
        if !writable || !at.is_multiple_of(len) || !in_sram {
            return Err(Refusal {
                reason: Reason::Busy,
                channels: 0,
            });
        }
        let rom = rom::Rom::find();
        let setup = rom::Setup::copy();
        cortex_m::interrupt::free(|_| {
            self.dma_check()?;
            // Read with interrupts off: an edge handled before has an earlier time.
            let off = buttons::now();
            // The set-up code runs from the stack. On again when dropped.
            let _mpu_off = mpu::Off::new();
            // SAFETY: the range and the source are checked above. Interrupts
            // are off, the service has parked core 1, the DMA rule holds and
            // only a channel's own transfers can change that. The MPU is off
            // and the table is that of `fault::flash_vectors`.
            let qmi_repaired = unsafe { rom.run(&setup, self.vectors, at, page) };
            buttons::take_late_edges(off);
            Ok(Ran { qmi_repaired })
        })
    }

    fn read(&mut self, at: u32, out: &mut [u8]) {
        let inside = u32::try_from(out.len())
            .ok()
            .and_then(|len| at.checked_add(len))
            .is_some_and(|end| end <= FLASH_BYTES);
        if !inside {
            out.fill(0xff);
            return;
        }
        for (i, byte) in out.iter_mut().enumerate() {
            let address = (UNCACHED + at as usize + i) as *const u8;
            // SAFETY: inside the flash, checked above, and mapped.
            *byte = unsafe { address.read_volatile() };
        }
    }
}
