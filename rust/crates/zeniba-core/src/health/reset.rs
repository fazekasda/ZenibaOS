//! Why the chip started, from what its reset registers say.

/// How this start came about.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ResetKind {
    PowerOn,
    /// The RESET button, which pulls the RUN pin.
    Button,
    /// The RESET button again within the window after a [`ResetKind::Button`].
    DoubleTap,
    /// The watchdog timer ran out.
    Watchdog,
    /// Any other reset: the firmware's own or the boot ROM's after a download. A
    /// crash ends here too and has its record. A debugger's reset
    /// (`SYSRESETREQ`) may leave the `CHIP_RESET` bits of an earlier RESET, and
    /// then shows as [`ResetKind::Button`] or [`ResetKind::DoubleTap`].
    Software,
}

/// What the registers say.
#[derive(Debug, Clone, Copy, Default)]
pub struct Cause {
    /// Our watchdog ran out.
    pub timed_out: bool,
    /// `WATCHDOG.REASON` is not zero: the watchdog made this reset. The RUN
    /// pin and power clear it.
    pub watchdog: bool,
    /// Power on or brown-out.
    pub power: bool,
    /// The RUN pin.
    pub run_pin: bool,
    /// The mark of a first tap was set.
    pub mark: bool,
}

/// The kind of the start. After [`ResetKind::Button`], and only then, the
/// caller sets the mark for the time of the window, and in every other case it
/// clears it.
pub fn classify(cause: Cause) -> ResetKind {
    // First the watchdog: the other bits can be left from an earlier reset,
    // which its reset does not touch.
    if cause.timed_out {
        ResetKind::Watchdog
    } else if cause.watchdog {
        ResetKind::Software
    } else if cause.run_pin {
        if cause.mark {
            ResetKind::DoubleTap
        } else {
            ResetKind::Button
        }
    } else if cause.power {
        ResetKind::PowerOn
    } else {
        ResetKind::Software
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kinds() {
        let run = Cause {
            run_pin: true,
            ..Cause::default()
        };
        let power = Cause {
            power: true,
            ..Cause::default()
        };
        assert_eq!(classify(run), ResetKind::Button);
        assert_eq!(classify(Cause { mark: true, ..run }), ResetKind::DoubleTap);
        assert_eq!(classify(power), ResetKind::PowerOn);
        assert_eq!(classify(Cause::default()), ResetKind::Software);
    }

    #[test]
    fn a_watchdog_reset_is_never_a_tap() {
        let left_over = Cause {
            watchdog: true,
            run_pin: true,
            mark: true,
            ..Cause::default()
        };
        assert_eq!(classify(left_over), ResetKind::Software);
        let stall = Cause {
            timed_out: true,
            ..left_over
        };
        assert_eq!(classify(stall), ResetKind::Watchdog);
    }
}
