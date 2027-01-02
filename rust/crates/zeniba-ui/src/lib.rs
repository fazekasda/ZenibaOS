//! Compositor, launcher, settings and error pages.
//!
//! `DESIGN.md` says who owns what, and what the wearer can trust.

#![no_std]
#![forbid(unsafe_code)]

mod compositor;
mod frame;
mod notices;
mod pages;
mod task;

pub use compositor::{Answer, Compositor, Input, Job, Order, Page, Rank, Unavailable};
pub use frame::{Frame, STRIP, STRIPS, Strip};
pub use notices::{BACKGROUND_EVERY_US, Gate, Notice, SHOW_US, SYSTEM_WAITING, Source, WAIT_US};
pub use pages::{Short, SystemNotice, SystemPage, SystemUi};
pub use task::{Command, Delivery, Event, Releases, carry_out, deliver, home_ends};
