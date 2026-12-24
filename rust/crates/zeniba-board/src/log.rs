//! Serial log over USB CDC.
//!
//! Lines go into a bounded buffer. A line that does not fit is dropped, so
//! writing never waits for the computer. The buffer keeps the oldest lines,
//! which are those of the start-up. RS26 replaces this with two ports.

use core::fmt::{self, Write};

use embassy_executor::Spawner;
use embassy_rp::peripherals::USB;
use embassy_rp::usb::{Driver, InterruptHandler};
use embassy_rp::{Peri, bind_interrupts};
use embassy_sync::blocking_mutex::raw::CriticalSectionRawMutex;
use embassy_sync::pipe::Pipe;
use embassy_usb::class::cdc_acm::device::{CdcAcmClass, Config as CdcConfig, State};
use embassy_usb::{Builder, UsbDevice};
use static_cell::{ConstStaticCell, StaticCell};

use crate::config;

bind_interrupts!(struct Irqs {
    USBCTRL_IRQ => InterruptHandler<USB>;
});

/// Text waiting for the computer.
static TEXT: Pipe<CriticalSectionRawMutex, 1024> = Pipe::new();

/// Longer lines are cut.
const LINE_BYTES: usize = 128;
/// Largest packet of a full-speed serial port.
const PACKET_BYTES: usize = 64;

/// Writes one line. Use it through [`crate::log!`]. Safe on both cores and in
/// interrupt handlers.
pub fn line(text: fmt::Arguments<'_>) {
    let mut line = Line {
        bytes: [0; LINE_BYTES],
        len: 0,
    };
    // `Line` never fails; a `Display` that does leaves a partial line.
    let _ = line.write_fmt(text);
    line.push(b"\r\n", LINE_BYTES);
    let Some(mut rest) = line.bytes.get(..line.len) else {
        return;
    };
    // Whole lines only, also with both cores writing.
    critical_section::with(|_| {
        if TEXT.free_capacity() < rest.len() {
            return;
        }
        while let Ok(n) = TEXT.try_write(rest) {
            rest = rest.get(n..).unwrap_or_default();
            if rest.is_empty() {
                break;
            }
        }
    });
}

/// `println!` for the serial log.
#[macro_export]
macro_rules! log {
    ($($arg:tt)*) => {
        $crate::log::line(format_args!($($arg)*))
    };
}

struct Line {
    bytes: [u8; LINE_BYTES],
    len: usize,
}

impl Line {
    /// Appends what fits below `limit`.
    fn push(&mut self, text: &[u8], limit: usize) {
        for (to, from) in self.bytes.iter_mut().take(limit).skip(self.len).zip(text) {
            *to = *from;
            self.len += 1;
        }
    }
}

impl Write for Line {
    /// Keeps two bytes free for the line end.
    fn write_str(&mut self, text: &str) -> fmt::Result {
        self.push(text.as_bytes(), LINE_BYTES - 2);
        Ok(())
    }
}

/// Starts the USB device with one serial port that sends the log.
pub fn start(spawner: Spawner, usb: Peri<'static, USB>) {
    static CONFIG_DESCRIPTOR: ConstStaticCell<[u8; 128]> = ConstStaticCell::new([0; 128]);
    static BOS_DESCRIPTOR: ConstStaticCell<[u8; 32]> = ConstStaticCell::new([0; 32]);
    static CONTROL: ConstStaticCell<[u8; 64]> = ConstStaticCell::new([0; 64]);
    static STATE: StaticCell<State<'static>> = StaticCell::new();

    let mut device = embassy_usb::Config::new(config::USB_VID, config::USB_PID);
    device.manufacturer = Some("ZenibaOS");
    device.product = Some("ZenibaOS Rust");
    let driver = Driver::new(usb, Irqs);
    // Each cell is taken once, because `usb` is consumed here.
    let mut builder = Builder::new(
        driver,
        device,
        CONFIG_DESCRIPTOR.take(),
        BOS_DESCRIPTOR.take(),
        &mut [],
        CONTROL.take(),
    );
    let port = CdcAcmClass::new(&mut builder, STATE.init(State::new()), CdcConfig::new());
    // A task spawns at most once, which holds here for the same reason.
    if let (Ok(device), Ok(sender)) = (run_device(builder.build()), send(port)) {
        spawner.spawn(device);
        spawner.spawn(sender);
    }
}

#[embassy_executor::task]
async fn run_device(mut device: UsbDevice<'static, Driver<'static, USB>>) -> ! {
    device.run().await
}

#[embassy_executor::task]
async fn send(mut port: CdcAcmClass<'static, Driver<'static, USB>>) -> ! {
    // Shorter than a full packet, so that no transfer needs an empty packet to
    // end it.
    let mut packet = [0; PACKET_BYTES - 1];
    loop {
        port.wait_connection().await;
        loop {
            let n = TEXT.read(&mut packet).await;
            let Some(text) = packet.get(..n) else { break };
            if port.write_packet(text).await.is_err() {
                break;
            }
        }
    }
}
