//! The four white LEDs on the back, on PWM slices 0 and 1 at about 3.8 kHz.
//!
//! While they are off the slices are stopped and the pins are driven low.
//! Dropping [`Lights`] turns them off and leaves the pins so.

use embassy_rp::Peri;
use embassy_rp::gpio::{Level, Output};
use embassy_rp::peripherals::{PWM_SLICE0, PWM_SLICE1};
use embassy_rp::pwm::{Config, Pwm};
use zeniba_core::power::duty;

use crate::config;

/// The two slices and the pins of the four lights.
pub struct Parts {
    pub slice_0: Peri<'static, PWM_SLICE0>,
    pub slice_1: Peri<'static, PWM_SLICE1>,
    pub cl0: Peri<'static, config::Light0Pin>,
    pub cl1: Peri<'static, config::Light1Pin>,
    pub cl2: Peri<'static, config::Light2Pin>,
    pub cl3: Peri<'static, config::Light3Pin>,
}

/// Who has the four pins now.
enum State {
    Off(#[allow(dead_code, reason = "held to keep the pins low")] [Output<'static>; 4]),
    On([Pwm<'static>; 2]),
}

/// The one owner of the rear lights.
pub struct Lights {
    parts: Parts,
    /// `None` only between two states, while the pins change hands.
    state: Option<State>,
    levels: [u8; 4],
}

impl Lights {
    /// Drives the four pins low.
    pub fn new(parts: Parts) -> Self {
        let mut lights = Self {
            parts,
            state: None,
            levels: [0; 4],
        };
        lights.off();
        lights
    }

    pub fn levels(&self) -> [u8; 4] {
        self.levels
    }

    /// Sets the brightness of CL0 to CL3, 0 for off.
    pub fn set(&mut self, levels: [u8; 4]) {
        self.levels = levels;
        if levels == [0; 4] {
            if matches!(self.state, Some(State::On(_))) {
                self.off();
            }
            return;
        }
        let [l0, l1, l2, l3] = levels;
        let settings = [(l0, l1), (l2, l3)].map(|(a, b)| {
            let mut settings = Config::default();
            // 65535 counts, so that the highest compare value is always on.
            settings.top = u16::MAX - 1;
            settings.compare_a = duty(a);
            settings.compare_b = duty(b);
            settings
        });
        if let Some(State::On(slices)) = &mut self.state {
            for (slice, settings) in slices.iter_mut().zip(&settings) {
                slice.set_config(settings);
            }
            return;
        }
        // The old owners go first: dropping one later would take the pins from
        // the new ones. The pins float for the few instructions in between.
        self.state = None;
        let [first, second] = settings;
        let parts = &self.parts;
        // SAFETY: the copies go only into `state`, which is empty here, and
        // nobody else can reach the originals in `parts`.
        self.state = Some(State::On(unsafe {
            [
                Pwm::new_output_ab(
                    parts.slice_0.clone_unchecked(),
                    parts.cl0.clone_unchecked(),
                    parts.cl1.clone_unchecked(),
                    first,
                ),
                Pwm::new_output_ab(
                    parts.slice_1.clone_unchecked(),
                    parts.cl2.clone_unchecked(),
                    parts.cl3.clone_unchecked(),
                    second,
                ),
            ]
        }));
    }

    /// Stops the slices and drives the pins low.
    fn off(&mut self) {
        // Dropping the slices releases the pins to their pull-downs.
        self.state = None;
        let parts = &self.parts;
        // SAFETY: as in `set`.
        self.state = Some(State::Off(unsafe {
            [
                Output::new(parts.cl0.clone_unchecked(), Level::Low),
                Output::new(parts.cl1.clone_unchecked(), Level::Low),
                Output::new(parts.cl2.clone_unchecked(), Level::Low),
                Output::new(parts.cl3.clone_unchecked(), Level::Low),
            ]
        }));
    }
}

impl Drop for Lights {
    fn drop(&mut self) {
        self.set([0; 4]);
        // Dropping an `Output` would leave its pin floating. Forgetting them
        // keeps the pins driven low.
        core::mem::forget(self.state.take());
    }
}
