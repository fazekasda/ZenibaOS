//! The one binding of `IO_IRQ_BANK0`, which all pins of the bank share. An
//! interrupt can be bound only once in the image.

use embassy_rp::{bind_interrupts, gpio};

use crate::{buttons, config};

bind_interrupts!(pub(crate) struct Bank0 {
    // The tearing signal of the panel, USB power and the six buttons.
    IO_IRQ_BANK0 => gpio::InterruptHandler<config::LcdTePin>,
        gpio::InterruptHandler<config::UsbPowerPin>, buttons::Edges;
});
