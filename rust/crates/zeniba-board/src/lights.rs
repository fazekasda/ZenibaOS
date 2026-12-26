//! The four white LEDs on the back, on PWM slices 0 and 1 at about 3.8 kHz.
//!
//! Off is the state after reset: the slices stopped and the pins held low by
//! the pull-downs of their pads. Dropping [`Lights`] turns them off.

use embassy_rp::Peri;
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

/// The one owner of the rear lights.
pub struct Lights {
    parts: Parts,
    /// The running slices, or `None` while all lights are off.
    running: Option<[Pwm<'static>; 2]>,
    levels: [u8; 4],
}

impl Lights {
    /// Touches nothing: the lights are off.
    pub fn new(parts: Parts) -> Self {
        Self {
            parts,
            running: None,
            levels: [0; 4],
        }
    }

    pub fn levels(&self) -> [u8; 4] {
        self.levels
    }

    /// Sets the brightness of CL0 to CL3, 0 for off.
    pub fn set(&mut self, levels: [u8; 4]) {
        self.levels = levels;
        if levels == [0; 4] {
            // Dropping a slice stops it and releases its pins.
            self.running = None;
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
        match &mut self.running {
            Some(slices) => {
                for (slice, settings) in slices.iter_mut().zip(&settings) {
                    slice.set_config(settings);
                }
            }
            None => {
                let [first, second] = settings;
                let parts = &self.parts;
                // SAFETY: the copies go only into `running`, which is empty
                // here, and nobody else can reach the originals in `parts`.
                self.running = Some(unsafe {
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
                });
            }
        }
    }
}
