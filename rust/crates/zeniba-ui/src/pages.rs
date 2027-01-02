//! The first system pages and the notice. Plain: a title, the facts and what
//! each button does. Text of an app is only ever drawn as text.

use core::fmt::{self, Write as _};

use zeniba_core::health::record::Record;
use zeniba_core::input::Button;
use zeniba_draw::canvas::Canvas;
use zeniba_draw::picture::WIDTH;
use zeniba_draw::text;

use crate::compositor::{Answer, Compositor, Page, Rank};
use crate::frame::STRIP;
use crate::notices::Notice;

/// The compositor with the pages and notices of the system.
pub type SystemUi<'m> = Compositor<'m, SystemPage, SystemNotice>;

const WHITE: u16 = 0xffff;
const GREY: u16 = 0xc618;
/// Page backgrounds: dark red, dark amber, and dark blue for a notice.
const RED: u16 = 0x5000;
const AMBER: u16 = 0x4a00;
const BLUE: u16 = 0x0011;

/// Left margin of a page and of a notice.
const LEFT: i32 = 8;
const PAGE_WIDTH: u32 = WIDTH as u32 - 16;
/// From one line of a page to the next, at scales 2 and 1.
const PITCH: i32 = 18;
const SMALL_PITCH: i32 = 10;
const DOTS: &str = "...";

/// At most `N` bytes of a text, cut between characters. It remembers the cut,
/// which shows as three dots.
#[derive(Clone, Copy)]
pub struct Short<const N: usize> {
    bytes: [u8; N],
    len: usize,
    cut: bool,
}

impl<const N: usize> Short<N> {
    pub fn new(text: &str) -> Self {
        let mut short = Self {
            bytes: [0; N],
            len: 0,
            cut: false,
        };
        short.push(text);
        short
    }

    fn push(&mut self, text: &str) {
        if self.cut {
            return;
        }
        let mut take = text.len().min(N.saturating_sub(self.len));
        while !text.is_char_boundary(take) {
            take = take.saturating_sub(1);
        }
        self.cut = take < text.len();
        let from = text.as_bytes().get(..take).unwrap_or_default();
        for (to, from) in self.bytes.iter_mut().skip(self.len).zip(from) {
            *to = *from;
        }
        self.len = self.len.saturating_add(take);
    }

    pub fn as_str(&self) -> &str {
        let bytes = self.bytes.get(..self.len).unwrap_or_default();
        core::str::from_utf8(bytes).unwrap_or_default()
    }
}

impl<const N: usize> fmt::Write for Short<N> {
    fn write_str(&mut self, text: &str) -> fmt::Result {
        self.push(text);
        Ok(())
    }
}

/// A block of text: up to `lines` lines at `y`, `pitch` apart. What does not
/// fit, or what `text` lost before, ends in three dots.
struct Block {
    y: i32,
    pitch: i32,
    scale: u32,
    lines: usize,
    colour: u16,
}

impl Block {
    fn draw<const N: usize>(&self, canvas: &mut Canvas<'_, WIDTH>, text: &Short<N>) {
        let cells = text::fits(PAGE_WIDTH, self.scale);
        let whole = text.as_str();
        let mut lines = text::lines(whole, PAGE_WIDTH, self.scale);
        let mut y = self.y;
        for n in 0..self.lines {
            let Some(line) = lines.next() else { return };
            let more = lines.clone().next().is_some();
            let last = n + 1 == self.lines;
            if (more && last) || (!more && text.cut) {
                // The end of a full line makes room for the dots. The line is
                // filled to there: a break at a space would drop a long name.
                let from = (line.as_ptr() as usize).saturating_sub(whole.as_ptr() as usize);
                let rest = whole.get(from..).unwrap_or(line);
                let rest = rest.split('\n').next().unwrap_or(line);
                let room = cells.saturating_sub(DOTS.len());
                let head = rest
                    .char_indices()
                    .nth(room)
                    .and_then(|(at, _)| rest.get(..at))
                    .unwrap_or(rest);
                canvas.text(LEFT, y, head, self.scale, self.colour);
                let after = i32::try_from(text::width(head, self.scale)).unwrap_or(i32::MAX);
                // Past the blank column of the head, if there is one.
                let gap = i32::try_from(self.scale).unwrap_or(0);
                let gap = if head.is_empty() { 0 } else { gap };
                let x = LEFT.saturating_add(after).saturating_add(gap);
                canvas.text(x, y, DOTS, self.scale, self.colour);
            } else {
                canvas.text(LEFT, y, line, self.scale, self.colour);
            }
            y = y.saturating_add(self.pitch);
        }
    }
}

/// A system page. Its answers are what the supervisor acts on.
#[derive(Clone, Copy)]
#[allow(
    clippy::large_enum_variant,
    reason = "no allocator: the texts lie in the value"
)]
pub enum SystemPage {
    /// The foreground process ended with an exception.
    Error {
        app: Short<32>,
        class: Short<48>,
        message: Short<256>,
        file: Short<64>,
        line: u32,
    },
    NotResponding {
        app: Short<32>,
    },
    /// The system restarted after a fault.
    Fault(Record),
}

impl SystemPage {
    pub fn error(app: &str, class: &str, message: &str, file: &str, line: u32) -> Self {
        Self::Error {
            app: Short::new(app),
            class: Short::new(class),
            message: Short::new(message),
            file: Short::new(file),
            line,
        }
    }

    /// The error page of a traceback as the VM writes it, of which the end is
    /// enough. `class` is said if the text has no last line.
    pub fn traceback(app: &str, text: &[u8], class: &str) -> Self {
        let text = core::str::from_utf8(text).unwrap_or_default();
        // The line of the error follows the last frame. Without a frame it is
        // the last line.
        let (mut place, mut said, mut last) = (None, None, None);
        for line in text.lines().filter(|line| !line.is_empty()) {
            if let Some(frame) = line.strip_prefix("  File \"") {
                place = Some(frame);
                said = None;
            } else if place.is_some() && said.is_none() {
                said = Some(line);
            }
            last = Some(line);
        }
        let said = said.or(last).unwrap_or(class);
        let (class, message) = said.split_once(": ").unwrap_or((said, ""));
        let (file, rest) = place
            .and_then(|frame| frame.split_once("\", line "))
            .unwrap_or_default();
        let digits = rest.split(|c: char| !c.is_ascii_digit()).next();
        let line = digits.and_then(|n| n.parse().ok()).unwrap_or(0);
        Self::error(app, class, message, file, line)
    }

    pub fn not_responding(app: &str) -> Self {
        Self::NotResponding {
            app: Short::new(app),
        }
    }
}

/// A title, one line at scale 2.
fn title(canvas: &mut Canvas<'_, WIDTH>, words: fmt::Arguments<'_>) {
    let mut line = Short::<64>::new("");
    // Writing into a `Short` does not fail.
    let _ = line.write_fmt(words);
    Block {
        y: 8,
        pitch: PITCH,
        scale: 2,
        lines: 1,
        colour: WHITE,
    }
    .draw(canvas, &line);
}

/// What the buttons do, at the bottom.
fn buttons(canvas: &mut Canvas<'_, WIDTH>, lines: [&str; 2]) {
    for (y, line) in [198, 218].into_iter().zip(lines) {
        canvas.text(LEFT, y, line, 2, WHITE);
    }
}

fn formatted<const N: usize>(words: fmt::Arguments<'_>) -> Short<N> {
    let mut short = Short::new("");
    // Writing into a `Short` does not fail.
    let _ = short.write_fmt(words);
    short
}

fn paint_fault(canvas: &mut Canvas<'_, WIDTH>, record: &Record) {
    title(canvas, format_args!("Restarted after a fault"));
    let code = formatted::<64>(format_args!(
        "Code {}: {:?}",
        record.reason as u8, record.reason
    ));
    let block = |y, scale, lines| Block {
        y,
        pitch: if scale == 2 { PITCH } else { SMALL_PITCH },
        scale,
        lines,
        colour: WHITE,
    };
    block(40, 2, 1).draw(canvas, &code);
    let at = formatted::<64>(format_args!(
        "Core {} after {} s",
        record.core,
        record.uptime_ms / 1000
    ));
    block(64, 2, 1).draw(canvas, &at);
    let place = formatted::<64>(format_args!("pc {:08x} lr {:08x}", record.pc, record.lr));
    block(88, 1, 1).draw(canvas, &place);
    // The source file and message of a panic, or the silent parties.
    let words = record.text.as_str();
    if !words.is_empty() {
        let mut full = formatted::<128>(format_args!("{words}"));
        if record.line != 0 {
            let _ = write!(full, " (line {})", record.line);
        }
        block(104, 2, 4).draw(canvas, &full);
    }
    buttons(canvas, ["A Continue", "HOME Continue"]);
}

impl Page for SystemPage {
    fn paint(&self, canvas: &mut Canvas<'_, WIDTH>) {
        match self {
            Self::Error {
                app,
                class,
                message,
                file,
                line,
            } => {
                canvas.clear(RED);
                let dots = if app.cut { DOTS } else { "" };
                title(canvas, format_args!("Error in {}{dots}", app.as_str()));
                Block {
                    y: 34,
                    pitch: PITCH,
                    scale: 2,
                    lines: 1,
                    colour: GREY,
                }
                .draw(canvas, class);
                Block {
                    y: 58,
                    pitch: PITCH,
                    scale: 2,
                    lines: 6,
                    colour: WHITE,
                }
                .draw(canvas, message);
                // A name that was cut keeps the line number after its dots.
                let dots = if file.cut { DOTS } else { "" };
                let place = formatted::<96>(format_args!("{}{dots}, line {line}", file.as_str()));
                // Not every error has a line.
                if *line != 0 {
                    Block {
                        y: 170,
                        pitch: SMALL_PITCH,
                        scale: 1,
                        lines: 2,
                        colour: GREY,
                    }
                    .draw(canvas, &place);
                }
                buttons(canvas, ["A Restart", "B Close (HOME too)"]);
            }
            Self::NotResponding { app } => {
                canvas.clear(AMBER);
                title(canvas, format_args!("Not responding"));
                let dots = if app.cut { DOTS } else { "" };
                let words =
                    formatted::<64>(format_args!("{}{dots} does not answer.", app.as_str()));
                Block {
                    y: 40,
                    pitch: PITCH,
                    scale: 2,
                    lines: 3,
                    colour: WHITE,
                }
                .draw(canvas, &words);
                buttons(canvas, ["A Wait", "B Stop"]);
            }
            Self::Fault(record) => {
                canvas.clear(RED);
                paint_fault(canvas, record);
            }
        }
    }

    fn rank(&self) -> Rank {
        match self {
            Self::Error { .. } => Rank::Error,
            Self::NotResponding { .. } => Rank::NotResponding,
            Self::Fault(_) => Rank::Fault,
        }
    }

    fn answer(&self, button: Button) -> Option<Answer> {
        match (self, button) {
            (Self::Error { .. }, Button::A) => Some(Answer::Restart),
            (Self::Error { .. }, Button::B | Button::Home) => Some(Answer::Close),
            // HOME is not taken: it ends the app, as anywhere.
            (Self::NotResponding { .. }, Button::A) => Some(Answer::Wait),
            (Self::NotResponding { .. }, Button::B) => Some(Answer::Stop),
            (Self::Fault(_), Button::A | Button::Home) => Some(Answer::Continue),
            _ => None,
        }
    }
}

/// A notice: who sends it, as the system names them, and up to two lines.
#[derive(Clone, Copy)]
pub struct SystemNotice {
    sender: Short<24>,
    words: Short<64>,
}

impl SystemNotice {
    /// `sender` comes from the system and never from the sender.
    pub fn new(sender: &str, words: &str) -> Self {
        Self {
            sender: Short::new(sender),
            words: Short::new(words),
        }
    }
}

const _: () = assert!(STRIP == 40, "the lines of a notice fill 40 rows");

impl Notice for SystemNotice {
    fn paint(&self, canvas: &mut Canvas<'_, WIDTH>) {
        canvas.clear(BLUE);
        Block {
            y: 2,
            pitch: SMALL_PITCH,
            scale: 1,
            lines: 1,
            colour: GREY,
        }
        .draw(canvas, &self.sender);
        Block {
            y: 11,
            pitch: 15,
            scale: 2,
            lines: 2,
            colour: WHITE,
        }
        .draw(canvas, &self.words);
    }
}

#[cfg(test)]
mod tests;
