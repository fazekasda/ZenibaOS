//! The task that owns the public volume, on core 0. It reads the folders of
//! [`TEST_APPS`] for the supervisor, and then the files that the processes ask
//! their owners for (`zeniba_pyapi::app`).

use embassy_futures::yield_now;
use embassy_sync::blocking_mutex::raw::CriticalSectionRawMutex;
use embassy_sync::channel::Channel;
use embassy_time::Instant;
use zeniba_board::flash::Blocking;
use zeniba_board::log;
use zeniba_core::supervisor::Place;
use zeniba_core::{ProcessId, Time};
use zeniba_pyapi::app::{AppFiles, Ask, FatDrive, Found, Probe, Probed, Refused, Reply};
use zeniba_store::public::Public;

use crate::system::{TEST_APPS, side};

/// The folder of an app was read: the place of the app in [`TEST_APPS`], and
/// what is in it.
pub type Looked = (u8, Result<Found, Refused>);

pub static FOUND: Channel<CriticalSectionRawMutex, Looked, 1> = Channel::new();
/// A file request of a process, with its operation.
pub static ASKS: Channel<CriticalSectionRawMutex, (ProcessId, u32, Ask), 2> = Channel::new();
/// The replies, for the owner of each side. An owner never waits for this task,
/// so this task may wait for an owner.
pub static REPLIES: [Channel<CriticalSectionRawMutex, (ProcessId, u32, Reply), 2>; 2] =
    [const { Channel::new() }; 2];

/// `volume` answers at once: its drive never says `Later`, so a probe ends in
/// its first step.
fn probe(volume: &mut FatDrive<'_, Blocking>, folder: &str) -> Result<Found, Refused> {
    let mut files = AppFiles::new(volume, folder)?;
    let now = Time(Instant::now().as_millis());
    match Probe::new().step(&mut files, now) {
        Probed::Done(found) => found,
        Probed::Waits(_) => Err(Refused::Drive),
    }
}

/// With `apps` it reads the folders of [`TEST_APPS`] first, which a safe start
/// leaves out. Without `front` it leaves out the app in front.
#[embassy_executor::task]
pub async fn drive(volume: Public<'static, Blocking>, apps: bool, front: bool) {
    let mut volume = FatDrive(volume);
    if apps {
        for (number, (place, folder)) in TEST_APPS.iter().enumerate() {
            if !front && *place == Place::Foreground {
                log!("system: app {} not started after a fault", folder);
                continue;
            }
            FOUND.send((number as u8, probe(&mut volume, folder))).await;
        }
    }
    loop {
        let (process, operation, ask) = ASKS.receive().await;
        let reply = ask.reply(&mut volume);
        if let Some(channel) = REPLIES.get(side(process.slot())) {
            channel.send((process, operation, reply)).await;
        }
        // Requests and room can both stay ready, and the other tasks of this
        // executor must get their turn between two of them.
        yield_now().await;
    }
}
