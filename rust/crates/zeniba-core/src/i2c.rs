//! What may be asked of the I2C bus, and how it fails.

/// The address of the clock chip. Only [`crate::pcf85063a`] talks to it.
pub const CLOCK_ADDRESS: u8 = 0x51;

/// A 7-bit address that an app may be given: any but the clock chip's and the
/// reserved ones, which include the general call that resets devices.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Address(u8);

impl Address {
    pub fn new(address: u8) -> Option<Self> {
        ((0x08..=0x77).contains(&address) && address != CLOCK_ADDRESS).then_some(Self(address))
    }

    pub fn get(self) -> u8 {
        self.0
    }
}

/// Why a transfer failed. A transfer that succeeds moved every byte, so there
/// is no short count.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BusError {
    /// The address or a byte was not acknowledged.
    NoDevice,
    /// SDA or SCL stayed low, also after an attempt to free the bus.
    Stuck,
    /// The transfer took too long.
    Timeout,
    /// An abort of the controller, or a buffer that it cannot take.
    Failed,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn addresses() {
        for address in [0x08, 0x50, 0x52, 0x77] {
            assert_eq!(Address::new(address).map(Address::get), Some(address));
        }
        for address in [0x00, 0x07, CLOCK_ADDRESS, 0x78, 0x7f, 0x80, 0xd1, 0xff] {
            assert_eq!(Address::new(address), None, "{address:#x}");
        }
    }
}
