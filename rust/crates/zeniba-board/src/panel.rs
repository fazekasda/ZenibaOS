//! ST7789 panel on an 8-bit parallel bus, driven by PIO and DMA.
//!
//! The start-up values and the orientation are those of the vendor driver,
//! which V1 also uses. RS21 adds the tearing signal, both resolutions and speed.

use embassy_rp::dma;
use embassy_rp::gpio::{Level, Output};
use embassy_rp::mode::Async;
use embassy_rp::peripherals::{DMA_CH0, PIO1};
use embassy_rp::pio::program::pio_asm;
use embassy_rp::pio::{
    Config, Direction, FifoJoin, InterruptHandler, Pio, ShiftConfig, ShiftDirection, StateMachine,
};
use embassy_rp::pwm::{self, Pwm};
use embassy_rp::{Peri, bind_interrupts, clocks};
use embassy_time::Timer;

use crate::config;

/// The picture as the wearer sees it. The panel itself is mounted turned.
pub const WIDTH: usize = 320;
pub const HEIGHT: usize = 240;

bind_interrupts!(struct Irqs {
    PIO1_IRQ_0 => InterruptHandler<PIO1>;
    DMA_IRQ_0 => dma::InterruptHandler<DMA_CH0>;
});

mod command {
    pub const SWRESET: u8 = 0x01;
    pub const SLPOUT: u8 = 0x11;
    pub const INVON: u8 = 0x21;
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

/// The given rows do not fit the panel.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BadArea;

/// The peripherals and pins of the panel.
pub struct Parts {
    pub pio: Peri<'static, config::LcdPio>,
    pub dma: Peri<'static, config::LcdDma>,
    pub power: Peri<'static, config::PowerEnPin>,
    pub backlight_slice: Peri<'static, config::BacklightSlice>,
    pub backlight: Peri<'static, config::BacklightPin>,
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

/// The panel. Keep it: dropping it releases the pins, the one of the rail too.
pub struct Panel {
    sm: StateMachine<'static, PIO1, 0>,
    dma: dma::Channel<'static, Async>,
    cs: Output<'static>,
    dc: Output<'static>,
    _rd: Output<'static>,
    _power: Output<'static>,
    backlight: Pwm<'static>,
    level: u8,
    /// Rows written so far without a gap from the top.
    filled: usize,
    /// One panel column on its way out. DMA reads it, so it is in SRAM with the
    /// rest of the panel.
    column: [u8; HEIGHT * 2],
}

impl Panel {
    /// Switches the rail on and starts the panel. The backlight stays off.
    pub async fn new(parts: Parts) -> Self {
        let mut backlight_off = pwm::Config::default();
        backlight_off.compare_a = 0;
        let backlight = Pwm::new_output_a(parts.backlight_slice, parts.backlight, backlight_off);
        let cs = Output::new(parts.cs, Level::High);
        let dc = Output::new(parts.dc, Level::Low);
        let rd = Output::new(parts.rd, Level::High);
        let power = Output::new(parts.power, Level::High);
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
        let wr = common.make_pio_pin(parts.wr);
        let d0 = common.make_pio_pin(parts.d0);
        let d1 = common.make_pio_pin(parts.d1);
        let d2 = common.make_pio_pin(parts.d2);
        let d3 = common.make_pio_pin(parts.d3);
        let d4 = common.make_pio_pin(parts.d4);
        let d5 = common.make_pio_pin(parts.d5);
        let d6 = common.make_pio_pin(parts.d6);
        let d7 = common.make_pio_pin(parts.d7);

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
            cs,
            dc,
            _rd: rd,
            _power: power,
            backlight,
            level: 0,
            filled: 0,
            column: [0; HEIGHT * 2],
        };
        panel.start().await;
        panel
    }

    async fn start(&mut self) {
        self.send(command::SWRESET, &[]);
        Timer::after_millis(150).await;
        for &(code, value) in SET_UP {
            self.send(code, value);
        }
        self.send(command::SLPOUT, &[]);
        Timer::after_millis(100).await;
        // Row order and scan order, as the vendor driver has them.
        self.send(command::MADCTL, &[0x90]);
        self.send(command::TEON, &[0x00]);
        self.send(command::STE, &[0x00, 0x00]);
        self.send(command::DISPON, &[]);
    }

    /// Writes whole rows of RGB565 pixels, from row `y` down. A whole frame is
    /// `y = 0` with [`HEIGHT`] rows.
    pub async fn write_rows(&mut self, y: usize, pixels: &[u16]) -> Result<(), BadArea> {
        let rows = pixels.len() / WIDTH;
        let end = y.checked_add(rows).ok_or(BadArea)?;
        if rows == 0 || !pixels.len().is_multiple_of(WIDTH) || end > HEIGHT {
            return Err(BadArea);
        }

        // The panel's columns are our rows. Both bounds are below 256.
        self.send(command::CASET, &[0, y as u8, 0, (end - 1) as u8]);
        let [high, low] = (WIDTH as u16 - 1).to_be_bytes();
        self.send(command::RASET, &[0, 0, high, low]);
        self.begin(command::RAMWR);
        self.dc.set_high();
        // The panel is turned, so its memory fills column by column of the
        // picture.
        for x in 0..WIDTH {
            let (lines, _) = pixels.as_chunks::<WIDTH>();
            for (to, line) in self.column.as_chunks_mut::<2>().0.iter_mut().zip(lines) {
                if let Some(pixel) = line.get(x) {
                    *to = pixel.to_be_bytes();
                }
            }
            if let Some(column) = self.column.get(..rows * 2) {
                self.sm.tx().dma_push(&mut self.dma, column, false).await;
            }
        }
        self.drain();
        self.cs.set_high();

        if y <= self.filled {
            self.filled = self.filled.max(end);
            self.light();
        }
        Ok(())
    }

    /// Sets the brightness, 0 for off. It takes effect once a whole picture has
    /// been written, from the top without a gap.
    pub fn set_backlight(&mut self, level: u8) {
        self.level = level;
        self.light();
    }

    fn light(&mut self) {
        let mut duty = pwm::Config::default();
        duty.compare_a = if self.filled < HEIGHT || self.level == 0 {
            0
        } else {
            // A cube curve from the lowest visible duty to full, close to the
            // vendor driver's gamma of 2.8.
            let span = u64::from(u16::MAX - config::BACKLIGHT_MIN_DUTY);
            let cube = u64::from(self.level).pow(3);
            config::BACKLIGHT_MIN_DUTY + (span * cube / 255_u64.pow(3)) as u16
        };
        self.backlight.set_config(&duty);
    }

    /// Selects the panel and sends a command byte.
    fn begin(&mut self, code: u8) {
        self.cs.set_high();
        self.dc.set_low();
        self.cs.set_low();
        self.push(code);
        self.drain();
    }

    /// A whole command with its value.
    fn send(&mut self, code: u8, value: &[u8]) {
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

    /// Waits until the last byte is on the bus.
    fn drain(&mut self) {
        while !self.sm.tx().empty() {
            core::hint::spin_loop();
        }
        // The last byte may still be on its way. It takes two PIO cycles, and
        // this is far longer.
        cortex_m::asm::delay(200);
    }
}
