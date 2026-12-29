//! Draws the screens that `rust/boot-check` expects, with the compositor, on the
//! computer. They never come from the emulator.
//!
//! `boot_screens DIR` writes `test.ppm`, `notice.ppm` and `blank.ppm`.
//! `boot_screens DIR UPTIME_MS PC LR LINE TEXT` writes `fault.ppm`, the page of
//! a panic on core 0.

use std::error::Error;
use std::path::Path;

use zeniba_core::health::record::{Reason, Record};
use zeniba_core::input::Micros;
use zeniba_core::{Generations, Slot};
use zeniba_draw::picture::{HEIGHT, High, WIDTH};
use zeniba_ui::{Frame, Order, STRIP, STRIPS, Source, Strip, SystemNotice, SystemPage, SystemUi};

const NOW: Micros = Micros(0);

/// The test picture of the image: one plain colour above, eight colour bars
/// below. Written again here, so that a change of the image's painting shows.
fn test_picture(frame: &mut High) {
    const BARS: [u16; 8] = [
        0xffff, 0xffe0, 0x07ff, 0x07e0, 0xf81f, 0xf800, 0x001f, 0x0000,
    ];
    for (y, row) in frame.iter_mut().enumerate() {
        for (x, pixel) in row.iter_mut().enumerate() {
            let bar = BARS.get(x / (WIDTH / BARS.len())).copied();
            *pixel = if y < HEIGHT / 2 {
                0x001f
            } else {
                bar.unwrap_or_default()
            };
        }
    }
}

/// Carries out `sends` sends, then writes what the panel shows.
fn write(ui: &mut SystemUi<'_>, sends: u8, path: &Path) -> Result<(), Box<dyn Error>> {
    for _ in 0..sends {
        let Some(Order::Send(job)) = ui.next(NOW) else {
            return Err("the compositor did not send".into());
        };
        job.done(NOW);
    }
    let mut out = format!("P6 {WIDTH} {HEIGHT} 255\n").into_bytes();
    let mut row = [0; WIDTH];
    for y in 0..HEIGHT {
        ui.screen_row(y, &mut row).map_err(|_| "a row is missing")?;
        for pixel in row {
            // RGB565 scaled to 8 bits, as `smoke.py` reads it back.
            let scale = |value: u16, max: u32| (u32::from(value) * 255 + max / 2) / max;
            for (value, max) in [
                (pixel >> 11, 31),
                (pixel >> 5 & 63, 63),
                (pixel & 31, 31),
            ] {
                out.push(u8::try_from(scale(value, max))?);
            }
        }
    }
    std::fs::write(path, out)?;
    Ok(())
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let dir = Path::new(args.first().ok_or("usage: boot_screens DIR [FAULT]")?);
    let mut strip: Strip = [[0; WIDTH]; STRIP];

    if let [_, uptime, pc, lr, line, text] = args.as_slice() {
        let mut record = Record::new(Reason::Panic, 0);
        record.uptime_ms = uptime.parse()?;
        record.pc = u32::from_str_radix(pc, 16)?;
        record.lr = u32::from_str_radix(lr, 16)?;
        record.line = line.parse()?;
        record.text.push(text);
        let mut ui = SystemUi::new(&mut strip, None);
        ui.show_page(SystemPage::Fault(record))
            .map_err(|_| "the page was refused")?;
        return write(&mut ui, STRIPS, &dir.join("fault.ppm"));
    }

    write(
        &mut SystemUi::new(&mut strip, None),
        STRIPS,
        &dir.join("blank.ppm"),
    )?;
    let mut frame: Box<High> = Box::new([[0; WIDTH]; HEIGHT]);
    test_picture(&mut frame);
    for (name, notice) in [("test.ppm", false), ("notice.ppm", true)] {
        let mut ui = SystemUi::new(&mut strip, None);
        let id = Generations::new().issue(Slot::Foreground);
        ui.start(id).map_err(|_| "the start was refused")?;
        ui.lend(id, Frame::High(&mut frame))
            .map_err(|_| "the frame was refused")?;
        if notice {
            // The notice of `zeniba-image`.
            let shown = SystemNotice::new("System", "This is a test notice.");
            ui.notify(Source::System, shown, NOW)
                .map_err(|_| "the notice was refused")?;
        }
        write(&mut ui, 1, &dir.join(name))?;
    }
    Ok(())
}
