//! ST7789 panel on an 8-bit parallel bus, driven by PIO and DMA.
//!
//! How a picture gets to the glass, and what that costs, is in DESIGN.md of
//! this crate.
//!
//! Origin: https://github.com/pimoroni/tufty2350 modules/c/st7789 at
//! ee84772fb7f7d5424e9593029caba815c6f89c80, MIT. The PIO program, the start-up
//! values, the orientation and the 44 MHz limit are the vendor driver's.
//! Copyright (c) 2026 Pimoroni Ltd, licenses/tufty2350-MIT.txt.

use embassy_rp::dma;
use embassy_rp::gpio::{Drive, Input, Level, Output, Pull, SlewRate};
use embassy_rp::mode::Async;
use embassy_rp::peripherals::{DMA_CH0, PIO1};
use embassy_rp::pio::program::pio_asm;
use embassy_rp::pio::{
    Config, Direction, FifoJoin, InterruptHandler, Pio, ShiftConfig, ShiftDirection, StateMachine,
};
use embassy_rp::pwm::{self, Pwm};
use embassy_rp::{Peri, bind_interrupts, clocks};
use embassy_time::{Duration, Instant, Timer, with_timeout};
use static_cell::ConstStaticCell;
use zeniba_draw::backlight;
use zeniba_draw::picture::COLUMN_BYTES;
pub use zeniba_draw::picture::{
    HEIGHT, High, LOW_HEIGHT, LOW_WIDTH, Low, LowRow, Picture, Row, WIDTH,
};

use crate::config;
use crate::irq::Bank0;

bind_interrupts!(struct Irqs {
    PIO1_IRQ_0 => InterruptHandler<PIO1>;
    DMA_IRQ_0 => dma::InterruptHandler<DMA_CH0>;
});

mod command {
    pub const SWRESET: u8 = 0x01;
    pub const SLPIN: u8 = 0x10;
    pub const SLPOUT: u8 = 0x11;
    pub const INVON: u8 = 0x21;
    pub const DISPOFF: u8 = 0x28;
    pub const DISPON: u8 = 0x29;
    pub const CASET: u8 = 0x2a;
    pub const RASET: u8 = 0x2b;
    pub const RAMWR: u8 = 0x2c;
    pub const TEON: u8 = 0x35;
    pub const MADCTL: u8 = 0x36;
    pub const COLMOD: u8 = 0x3a;
    pub const STE: u8 = 0x44;
}

/// Command and value pairs between the reset and the end of sleep: pixel
/// format, porches, voltages, frame rate and gamma.
const SET_UP: &[(u8, &[u8])] = &[
    (command::COLMOD, &[0x05]),
    (0xb2, &[0x0c, 0x0c, 0x00, 0x33, 0x33]),
    (0xc0, &[0x2c]),
    (0xc2, &[0x01]),
    (0xc3, &[0x0f]),
    (0xc4, &[0x20]),
    (0xd0, &[0xa4, 0xa1]),
    (0xc6, &[0x0f]),
    (0xb0, &[0x00, 0xc0]),
    (0xb7, &[0x35]),
    (0xbb, &[0x1b]),
    (
        0xe0,
        &[
            0xf0, 0x00, 0x06, 0x04, 0x05, 0x05, 0x31, 0x44, 0x48, 0x36, 0x12, 0x12, 0x2b, 0x34,
        ],
    ),
    (
        0xe1,
        &[
            0xf0, 0x0b, 0x0f, 0x0f, 0x0d, 0x26, 0x31, 0x43, 0x47, 0x38, 0x14, 0x14, 0x2c, 0x32,
        ],
    ),
    (command::INVON, &[]),
];

/// The longest wait for the tearing signal, V1's. The picture is sent then.
const TEARING_LIMIT: Duration = Duration::from_millis(50);
/// After SLPIN and SLPOUT the next command waits this long, and the next of
/// these two this long (ST7789V data sheet).
const AFTER_SLEEP_COMMAND: Duration = Duration::from_millis(5);
const BETWEEN_SLEEP_COMMANDS: Duration = Duration::from_millis(120);

/// One buffer holds eight whole columns, or 48 columns of a strip of 40 rows.
const BLOCK_BYTES: usize = 8 * COLUMN_BYTES;

/// One block is on its way to the panel while the next is filled. DMA reads
/// only these, so they are static: that keeps them in SRAM.
static BLOCKS: ConstStaticCell<[[u8; BLOCK_BYTES]; 2]> =
    ConstStaticCell::new([[0; BLOCK_BYTES]; 2]);

/// What happened so far, as V1 counts it. The times are of whole pictures, from
/// the write command to the last byte on the bus, 0 before the first one.
#[derive(Debug, Default, Clone, Copy)]
pub struct Stats {
    /// Whole pictures sent.
    pub frames: u32,
    pub last_us: u32,
    pub min_us: u32,
    pub max_us: u32,
    /// Tearing signals that came.
    pub te_waits: u32,
    /// Waits that ended without one.
    pub te_timeouts: u32,
}

impl Stats {
    fn frame(&mut self, us: u32) {
        self.frames = self.frames.wrapping_add(1);
        self.last_us = us;
        self.max_us = self.max_us.max(us);
        if self.min_us == 0 || us < self.min_us {
            self.min_us = us;
        }
    }
}

/// The peripherals and pins of the panel.
pub struct Parts {
    pub pio: Peri<'static, config::LcdPio>,
    pub dma: Peri<'static, config::LcdDma>,
    pub power: Peri<'static, config::PowerEnPin>,
    pub backlight_slice: Peri<'static, config::BacklightSlice>,
    pub backlight: Peri<'static, config::BacklightPin>,
    pub te: Peri<'static, config::LcdTePin>,
    pub cs: Peri<'static, config::LcdCsPin>,
    pub dc: Peri<'static, config::LcdDcPin>,
    pub wr: Peri<'static, config::LcdWrPin>,
    pub rd: Peri<'static, config::LcdRdPin>,
    pub d0: Peri<'static, config::LcdD0Pin>,
    pub d1: Peri<'static, config::LcdD1Pin>,
    pub d2: Peri<'static, config::LcdD2Pin>,
    pub d3: Peri<'static, config::LcdD3Pin>,
    pub d4: Peri<'static, config::LcdD4Pin>,
    pub d5: Peri<'static, config::LcdD5Pin>,
    pub d6: Peri<'static, config::LcdD6Pin>,
    pub d7: Peri<'static, config::LcdD7Pin>,
}

/// Shows that the rail of the panel and the I2C devices is on and has had its
/// time to settle. Only a started panel hands it out, and the panel has to stay
/// for as long as the rail is needed.
#[derive(Clone, Copy)]
pub struct Rail(());

/// The panel. Keep it: dropping it releases the pins, the one of the rail too.
pub struct Panel {
    sm: StateMachine<'static, PIO1, 0>,
    dma: dma::Channel<'static, Async>,
    te: Input<'static, Async>,
    cs: Output<'static>,
    dc: Output<'static>,
    _rd: Output<'static>,
    _power: Output<'static>,
    backlight: Pwm<'static>,
    level: u8,
    asleep: bool,
    /// When SLPIN or SLPOUT was last sent.
    switched: Instant,
    /// Rows written so far without a gap from the top.
    filled: usize,
    blocks: &'static mut [[u8; BLOCK_BYTES]; 2],
    stats: Stats,
}

/// The panel while chip select is low for a picture. Dropping it, also with the
/// future that holds it, ends the write: the state machine clocks out what is
/// left in its FIFO, at most 9 bytes, and chip select goes high. A DMA
/// transfer borrows from this, so it is dropped first, which stops the channel.
struct Selected<'a>(&'a mut Panel);

impl Drop for Selected<'_> {
    fn drop(&mut self) {
        self.0.drain();
        self.0.cs.set_high();
    }
}

impl Panel {
    /// Switches the rail on and starts the panel. The backlight stays off.
    ///
    /// The interrupts of the DMA channel and the tearing signal are enabled on
    /// the core that runs this. Use the panel on that core.
    pub async fn new(parts: Parts) -> Self {
        let mut backlight_off = pwm::Config::default();
        backlight_off.compare_a = 0;
        let backlight = Pwm::new_output_a(parts.backlight_slice, parts.backlight, backlight_off);
        let mut cs = Output::new(parts.cs, Level::High);
        let mut dc = Output::new(parts.dc, Level::Low);
        let mut rd = Output::new(parts.rd, Level::High);
        // Embassy leaves a pad at 2 mA. V1 runs these at the reset value.
        for pin in [&mut cs, &mut dc, &mut rd] {
            pin.set_drive_strength(Drive::_4mA);
        }
        let power = Output::new(parts.power, Level::High);
        // V1 leaves the pull-down of reset on this input.
        let te = Input::new_async(parts.te, Bank0, Pull::Down);
        Timer::after_millis(config::POWER_SETTLE_MS).await;

        let Pio {
            mut common,
            mut sm0,
            ..
        } = Pio::new(parts.pio, Irqs);
        // One byte on the data pins, then the write strobe's rising edge.
        let program = pio_asm!(
            ".side_set 1",
            ".wrap_target",
            "out pins, 8 side 0",
            "nop side 1",
            ".wrap",
        );
        let mut wr = common.make_pio_pin(parts.wr);
        let mut d0 = common.make_pio_pin(parts.d0);
        let mut d1 = common.make_pio_pin(parts.d1);
        let mut d2 = common.make_pio_pin(parts.d2);
        let mut d3 = common.make_pio_pin(parts.d3);
        let mut d4 = common.make_pio_pin(parts.d4);
        let mut d5 = common.make_pio_pin(parts.d5);
        let mut d6 = common.make_pio_pin(parts.d6);
        let mut d7 = common.make_pio_pin(parts.d7);
        // Drive and slew as V1 has them.
        for pin in [
            &mut wr, &mut d0, &mut d1, &mut d2, &mut d3, &mut d4, &mut d5, &mut d6, &mut d7,
        ] {
            pin.set_drive_strength(Drive::_4mA);
            pin.set_slew_rate(SlewRate::Slow);
        }

        let mut pio = Config::default();
        pio.use_program(&common.load_program(&program.program), &[&wr]);
        pio.set_out_pins(&[&d0, &d1, &d2, &d3, &d4, &d5, &d6, &d7]);
        pio.fifo_join = FifoJoin::TxOnly;
        pio.shift_out = ShiftConfig {
            auto_fill: true,
            threshold: 8,
            direction: ShiftDirection::Left,
        };
        // The next half step at or above the exact divider.
        let halves = (clocks::clk_sys_freq() * 2)
            .div_ceil(config::LCD_PIO_MAX_HZ)
            .max(2);
        pio.clock_divider_x256 = halves * 128;
        // The configuration comes first: it moves the block's window to GPIO16.
        sm0.set_config(&pio);
        sm0.set_pin_dirs(
            Direction::Out,
            &[&wr, &d0, &d1, &d2, &d3, &d4, &d5, &d6, &d7],
        );
        sm0.set_enable(true);

        let mut panel = Self {
            sm: sm0,
            dma: dma::Channel::new(parts.dma, Irqs),
            te,
            cs,
            dc,
            _rd: rd,
            _power: power,
            backlight,
            level: 0,
            asleep: false,
            switched: Instant::now(),
            filled: 0,
            blocks: BLOCKS.take(),
            stats: Stats::default(),
        };
        panel.start().await;
        panel
    }

    async fn start(&mut self) {
        self.command(command::SWRESET, &[]);
        Timer::after_millis(150).await;
        for &(code, value) in SET_UP {
            self.command(code, value);
        }
        self.command(command::SLPOUT, &[]);
        self.switched = Instant::now();
        Timer::after_millis(100).await;
        // Row order and scan order, as the vendor driver has them.
        self.command(command::MADCTL, &[0x90]);
        self.command(command::TEON, &[0x00]);
        self.command(command::STE, &[0x00, 0x00]);
        self.command(command::DISPON, &[]);
    }

    /// Sends a picture. A whole one starts with the tearing signal, so that the
    /// panel does not show parts of two pictures. A strip starts at once.
    ///
    /// The future may be dropped at any time. The panel then holds a part of
    /// the picture and takes the next one as usual.
    pub async fn send(&mut self, picture: &Picture<'_>) {
        self.wait_since_switch(AFTER_SLEEP_COMMAND).await;
        let top = picture.top();
        let rows = picture.rows();
        // The panel's columns are our rows. `top + rows` is at most `HEIGHT`,
        // so both bounds are below 256.
        self.command(command::CASET, &[0, top as u8, 0, (top + rows - 1) as u8]);
        let [high, low] = (WIDTH as u16 - 1).to_be_bytes();
        self.command(command::RASET, &[0, 0, high, low]);
        // Filled before the wait, so that the bytes follow the signal at once.
        let [first, _] = &mut *self.blocks;
        let mut len = picture.columns(0, first).len();
        // A sleeping panel gives no signal.
        if picture.is_whole() && !self.asleep {
            self.wait_for_tearing().await;
        }

        let started = Instant::now();
        {
            let selected = Selected(self);
            selected.0.begin(command::RAMWR);
            selected.0.dc.set_high();
            let panel = &mut *selected.0;
            let [first, second] = &mut *panel.blocks;
            let (mut ready, mut spare) = (first, second);
            // The panel is turned, so its memory fills column by column of the
            // picture.
            let stride = rows * 2;
            let mut column = len / stride;
            while len > 0 {
                let bytes = ready.get(..len).unwrap_or_default();
                let transfer = panel.sm.tx().dma_push(&mut panel.dma, bytes, false);
                // The next block, while DMA sends this one.
                let next = picture.columns(column, spare).len();
                transfer.await;
                column += next / stride;
                len = next;
                core::mem::swap(&mut ready, &mut spare);
            }
        }
        let us = u32::try_from(started.elapsed().as_micros()).unwrap_or(u32::MAX);
        if picture.is_whole() {
            self.stats.frame(us);
        }

        if top <= self.filled {
            self.filled = self.filled.max(top + rows);
            self.light();
        }
    }

    async fn wait_for_tearing(&mut self) {
        // The signal is high while the panel does not scan.
        match with_timeout(TEARING_LIMIT, self.te.wait_for_rising_edge()).await {
            Ok(()) => self.stats.te_waits = self.stats.te_waits.wrapping_add(1),
            Err(_) => self.stats.te_timeouts = self.stats.te_timeouts.wrapping_add(1),
        }
    }

    pub fn rail(&self) -> Rail {
        Rail(())
    }

    pub fn stats(&self) -> Stats {
        self.stats
    }

    /// Sets the brightness, 0 for off. The light stays off until a whole
    /// picture has been written, from the top without a gap, and while the
    /// panel sleeps.
    pub fn set_backlight(&mut self, level: u8) {
        self.level = level;
        self.light();
    }

    /// Turns the light and the picture off and puts the panel to sleep. The
    /// panel keeps its memory, and the rail stays on.
    pub async fn sleep(&mut self) {
        self.wait_since_switch(BETWEEN_SLEEP_COMMANDS).await;
        // Before the last wait, so that a dropped future leaves it right.
        self.asleep = true;
        self.light();
        self.command(command::DISPOFF, &[]);
        self.command(command::SLPIN, &[]);
        self.switched = Instant::now();
        self.wait_since_switch(AFTER_SLEEP_COMMAND).await;
    }

    /// Ends the sleep. The panel shows what its memory holds, at the brightness
    /// set last. If the future is dropped, call it again.
    pub async fn wake(&mut self) {
        self.wait_since_switch(BETWEEN_SLEEP_COMMANDS).await;
        self.command(command::SLPOUT, &[]);
        self.switched = Instant::now();
        self.wait_since_switch(AFTER_SLEEP_COMMAND).await;
        self.command(command::DISPON, &[]);
        self.asleep = false;
        self.light();
    }

    async fn wait_since_switch(&self, gap: Duration) {
        let until = self.switched + gap;
        if Instant::now() < until {
            Timer::at(until).await;
        }
    }

    fn light(&mut self) {
        let mut duty = pwm::Config::default();
        duty.compare_a = if self.filled < HEIGHT || self.asleep {
            0
        } else {
            backlight::duty(self.level)
        };
        self.backlight.set_config(&duty);
    }

    /// Selects the panel and sends a command byte.
    fn begin(&mut self, code: u8) {
        // A transfer that was dropped may have left bytes in the FIFO.
        self.drain();
        self.cs.set_high();
        self.dc.set_low();
        self.cs.set_low();
        self.push(code);
        self.drain();
    }

    /// A whole command with its value.
    fn command(&mut self, code: u8, value: &[u8]) {
        self.begin(code);
        self.dc.set_high();
        for &byte in value {
            self.push(byte);
        }
        self.drain();
        self.cs.set_high();
    }

    fn push(&mut self, byte: u8) {
        // The state machine shifts out the top byte first.
        while !self.sm.tx().try_push(u32::from(byte) << 24) {
            core::hint::spin_loop();
        }
    }

    /// Waits until the last byte is on the bus, which takes under half a
    /// microsecond with a full FIFO. The state machine reports a stall when it
    /// has nothing left to shift, and reports it again while it waits.
    fn drain(&mut self) {
        let tx = self.sm.tx();
        // Clears what an earlier wait left.
        tx.stalled();
        while !tx.stalled() {
            core::hint::spin_loop();
        }
    }
}
