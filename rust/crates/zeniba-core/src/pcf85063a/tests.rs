//! The register cases of `test_time`, `test_rtc_bus` and the chip side of
//! `test_rtc_clock_sync` of the C host tests, against a fake chip.
//!
//! Left out:
//! - `zb_time_to_seconds` and the text cases are in `calendar`.
//! - Invalid times given to a set: a `Utc` cannot hold one.
//! - Short counts and a count above the length: a transfer of [`ClockBus`]
//!   moves every byte or is an error.
//! - The unset status with a decoded value: there is no value to misuse.
//! - The always-on timer: there is none here, so the cases that keep, copy or
//!   refuse it have no subject. A chip time before 2025 is in `calendar`.

use core::future::Future;
use core::pin::pin;
use core::task::{Context, Poll, Waker};

use super::*;

/// The fake's futures are always ready.
fn run<T>(future: impl Future<Output = T>) -> T {
    let mut context = Context::from_waker(Waker::noop());
    match pin!(future).poll(&mut context) {
        Poll::Ready(value) => value,
        Poll::Pending => panic!("the fake never waits"),
    }
}

/// The chip's registers. Each transfer takes the next entry of `fail`.
struct Fake {
    registers: [u8; ALL],
    fail: [Option<BusError>; 8],
    /// Seconds that pass between the write of a time and the next read.
    advance: i32,
    /// The device acknowledges writes and keeps what it had.
    deaf: bool,
    /// Writes of a time, and reads.
    sets: usize,
    reads: usize,
    transfers: usize,
}

/// 2026-01-01 09:00:00, running.
const STALE: [u8; TIME] = [0x00, 0x00, 0x09, 0x01, 0x04, 0x01, 0x26];
/// 2026-12-05 13:45:09, a Saturday.
const WANT: [u8; TIME] = [0x09, 0x45, 0x13, 0x05, 0x06, 0x12, 0x26];
/// The value after power on: 2000-01-01 00:00:00 with the flag.
const POWER_ON: [u8; TIME] = [0x80, 0x00, 0x00, 0x01, 0x06, 0x01, 0x00];

fn want() -> Utc {
    Utc(DateTime::parse("2026-12-05 13:45:09").unwrap())
}

impl Fake {
    fn holding(time: [u8; TIME]) -> Self {
        let mut registers = [0; ALL];
        registers[4..].copy_from_slice(&time);
        Self {
            registers,
            fail: [None; 8],
            advance: 0,
            deaf: false,
            sets: 0,
            reads: 0,
            transfers: 0,
        }
    }

    fn time(&self) -> [u8; TIME] {
        self.registers[4..].try_into().unwrap()
    }

    fn step(&mut self) -> Result<(), BusError> {
        let failure = self.fail[self.transfers];
        self.transfers += 1;
        failure.map_or(Ok(()), Err)
    }
}

impl ClockBus for &mut Fake {
    async fn write(&mut self, bytes: &[u8]) -> Result<(), BusError> {
        let (&address, data) = bytes.split_first().unwrap();
        if address == SECONDS {
            self.sets += 1;
        }
        self.step()?;
        if self.deaf {
            return Ok(());
        }
        if address == CONTROL_1 && data == [SOFTWARE_RESET] {
            self.registers = [0; ALL];
            self.registers[4..].copy_from_slice(&POWER_ON);
            return Ok(());
        }
        let from = usize::from(address);
        self.registers[from..from + data.len()].copy_from_slice(data);
        if address == SECONDS && self.advance != 0 {
            let time = decode(self.time()).unwrap().unwrap();
            let seconds = time.0.seconds().checked_add_signed(self.advance).unwrap();
            let later = Utc(DateTime::from_seconds(seconds).unwrap());
            self.registers[4..].copy_from_slice(&encode(later));
        }
        Ok(())
    }

    async fn write_read(&mut self, bytes: &[u8], buffer: &mut [u8]) -> Result<(), BusError> {
        assert_eq!(bytes, [CONTROL_1]);
        self.reads += 1;
        self.step()?;
        buffer.copy_from_slice(&self.registers);
        Ok(())
    }
}

#[test]
fn registers() {
    assert_eq!(decode(WANT), Ok(Some(want())));
    assert_eq!(encode(want()), WANT);
    let mut stopped = WANT;
    stopped[0] |= 0x80;
    assert_eq!(decode(stopped), Ok(None));
    assert_eq!(decode(POWER_ON), Ok(None));
    // A wrong weekday register does not matter.
    let mut other_day = WANT;
    other_day[4] = 1;
    assert_eq!(decode(other_day), Ok(Some(want())));
    for bad in [
        // No BCD number.
        [0x0a, 0x45, 0x13, 0x05, 0x06, 0x12, 0x26],
        [0x00, 0x00, 0x00, 0x01, 0x00, 0x01, 0xa0],
        // 30 February, hour 24.
        [0x00, 0x00, 0x00, 0x30, 0x00, 0x02, 0x26],
        [0x00, 0x00, 0x24, 0x01, 0x00, 0x01, 0x26],
        [0xff; TIME],
    ] {
        assert_eq!(decode(bad), Err(ClockError::Invalid), "{bad:?}");
    }
    assert!(decode([0x00, 0x00, 0x00, 0x29, 0x04, 0x02, 0x24]).is_ok());
}

#[test]
fn read() {
    for (time, expected) in [(WANT, Some(ChipTime(want()))), (POWER_ON, None)] {
        let mut fake = Fake::holding(time);
        assert_eq!(run(Clock::new(&mut fake).read()), Ok(expected));
        assert_eq!((fake.reads, fake.transfers), (1, 1));
    }
    let mut fake = Fake::holding(WANT);
    fake.fail[0] = Some(BusError::NoDevice);
    assert_eq!(
        run(Clock::new(&mut fake).read()),
        Err(ClockError::Bus(BusError::NoDevice))
    );
    // A stopped chip's time is not trusted, whatever its flag says.
    let mut fake = Fake::holding(WANT);
    fake.registers[0] = STOP;
    assert_eq!(run(Clock::new(&mut fake).read()), Ok(None));
}

#[test]
fn set_and_verify() {
    let mut fake = Fake::holding(STALE);
    assert_eq!(run(Clock::new(&mut fake).set(want())), Ok(ChipTime(want())));
    assert_eq!(fake.time(), WANT);
    // The control check, the one write and the read-back.
    assert_eq!((fake.sets, fake.reads, fake.transfers), (1, 2, 3));
}

/// An error at each transfer of a set. A failed write is not read back.
#[test]
fn set_fails_at_each_step() {
    for (step, reads) in [(0, 1), (1, 1), (2, 2)] {
        for error in [BusError::Timeout, BusError::NoDevice, BusError::Stuck] {
            let mut fake = Fake::holding(STALE);
            fake.fail[step] = Some(error);
            assert_eq!(
                run(Clock::new(&mut fake).set(want())),
                Err(ClockError::Bus(error))
            );
            assert_eq!(fake.reads, reads, "step {step}");
            assert_eq!(fake.transfers, step + 1);
        }
    }
}

#[test]
fn read_back_does_not_match() {
    for (advance, expected) in [
        (VERIFY_SLACK_S as i32, None),
        (VERIFY_SLACK_S as i32 + 1, Some(ClockError::Mismatch)),
        (-1, Some(ClockError::Mismatch)),
    ] {
        let mut fake = Fake::holding(STALE);
        fake.advance = advance;
        let set = run(Clock::new(&mut fake).set(want()));
        assert_eq!(set.err(), expected, "{advance}");
    }
    // The device acknowledges and keeps the old time.
    let mut fake = Fake::holding(STALE);
    fake.deaf = true;
    assert_eq!(
        run(Clock::new(&mut fake).set(want())),
        Err(ClockError::Mismatch)
    );
    // The flag stays set.
    let mut fake = Fake::holding(POWER_ON);
    fake.deaf = true;
    assert_eq!(
        run(Clock::new(&mut fake).set(want())),
        Err(ClockError::StillNotSet)
    );
}

#[test]
fn start() {
    let mut fake = Fake::holding(WANT);
    fake.registers[0] = CAP_SEL;
    let start = run(Clock::new(&mut fake).start()).unwrap();
    assert_eq!(
        start,
        Start {
            reset: false,
            time: Some(ChipTime(want())),
        }
    );
    // Nothing is written to a good chip.
    assert_eq!((fake.reads, fake.transfers), (2, 2));
    for control in [STOP, TWELVE_HOUR, EXT_TEST] {
        let mut fake = Fake::holding(WANT);
        fake.registers[0] = control | CAP_SEL;
        let start = run(Clock::new(&mut fake).start()).unwrap();
        assert_eq!(
            start,
            Start {
                reset: true,
                time: None,
            }
        );
        assert_eq!(fake.registers[0], CAP_SEL);
    }
    let mut fake = Fake::holding(WANT);
    fake.registers[0] = STOP;
    fake.deaf = true;
    assert_eq!(run(Clock::new(&mut fake).start()), Err(ClockError::Control));
}

#[test]
fn impossible_control_byte() {
    for control in [0xff, 1 << 6, 1 << 4, 1 << 3, STOP | 1 << 3] {
        let mut fake = Fake::holding(WANT);
        fake.registers[0] = control;
        let mut clock = Clock::new(&mut fake);
        assert_eq!(run(clock.start()), Err(ClockError::Control), "{control:#x}");
        assert_eq!(run(clock.read()), Err(ClockError::Control));
        assert_eq!(run(clock.set(want())), Err(ClockError::Control));
        // Nothing was written: no reset, and the time is kept.
        assert_eq!((fake.reads, fake.transfers), (3, 3));
        assert_eq!(fake.time(), WANT);
    }
}
