//! What the panel shows and what is to be sent next.
//!
//! No clock, lock or allocator: events come in as calls, and [`Compositor::next`]
//! hands out one order at a time. A send borrows the compositor, so nothing
//! changes while it lasts.

use zeniba_core::input::{
    Action, AppButton, BUTTONS, Button, ButtonEvent, Focus, Micros, Routed, Router,
};
use zeniba_core::{Error, ProcessId};
use zeniba_draw::canvas::Canvas;
use zeniba_draw::picture::{HEIGHT, Picture, Row, WIDTH};

use crate::frame::{Frame, STRIP, STRIPS, Strip, copy_top};
use crate::notices::{Notice, Notices, Source};

/// A system page: the whole panel. It can draw any part of itself at any time.
pub trait Page {
    /// Draws the whole page on black, in the coordinates of the panel. The
    /// canvas holds only a part of it.
    fn paint(&self, canvas: &mut Canvas<'_, WIDTH>);
    fn rank(&self) -> Rank;
    /// What a press of `button` says. HOME closes the page if it has an answer.
    fn answer(&self, button: Button) -> Option<Answer>;
}

/// The kinds of pages, the first the most urgent. There is one of each at most.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Rank {
    /// The system restarted after a fault.
    Fault,
    /// The foreground process ended with an error.
    Error,
    /// The foreground process does not respond. It goes with the process.
    NotResponding,
}

const RANKS: usize = 3;

/// What the wearer chose on a page.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Answer {
    Restart,
    Close,
    Wait,
    /// The page stays until the process has ended.
    Stop,
    Continue,
}

/// What a button event means. A release names what its press named.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Input {
    /// For this process, which was in front at the press.
    App(ProcessId, AppButton, Action),
    /// The page of this rank was answered, which was put up with this number.
    Answer(Rank, u32, Answer),
    /// HOME, where no page took it, and the process that the wearer saw at the
    /// press: the one whose frame was on the panel, or the one that the "not
    /// responding" page on it was about. `None` when neither was there, and
    /// then HOME has nothing to end.
    Home(Option<ProcessId>, Action),
}

/// A row of the panel that cannot be told without reading the panel: the app
/// draws, or has ended, or a send is due.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Unavailable;

/// What the caller has to do next.
#[must_use]
pub enum Order<'c, 'm, P: Page, N: Notice> {
    /// Send the picture to the panel, then call [`Job::done`].
    Send(Job<'c, 'm, P, N>),
    /// Stop the process wherever it is, at the latest after 100 ms, and lend
    /// its frame. A `present` that comes first does the same.
    Pause(ProcessId),
    /// The process goes on, with its frame back.
    Resume(ProcessId, Frame<'m>),
}

/// A send that is under way.
pub struct Job<'c, 'm, P: Page, N: Notice> {
    ui: &'c mut Compositor<'m, P, N>,
    what: What,
}

#[derive(Clone, Copy)]
enum What {
    /// The app's frame, with the notice over it.
    Frame { notice: Option<u64> },
    /// The top rows alone: a notice, or what it covered.
    Top { notice: Option<u64>, saved: bool },
    /// One strip of a page or of the blank screen.
    Strip { surface: Surface, n: u8 },
}

/// What is drawn in strips.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Surface {
    Blank,
    Page(u32),
}

/// What the panel holds, the top rows of a notice apart.
#[derive(Clone, Copy)]
enum Panel {
    Nothing,
    /// A whole frame, of this process or an ended one.
    App,
    /// The first strips of a page or of the blank screen.
    System {
        surface: Surface,
        strips: u8,
    },
}

/// What the wearer can answer to.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Seen {
    /// The frame of this process. A later process never matches it: a slot
    /// counts its generations up and comes back to one only after 4 billion.
    App(ProcessId),
    /// A whole page.
    Page(u32),
    /// Anything else. Presses go to nobody.
    Other,
}

/// What was seen when, so that an event that comes late goes to what was up at
/// its time.
struct History {
    now: Seen,
    since: Micros,
    before: Seen,
    before_since: Micros,
}

impl History {
    fn set(&mut self, seen: Seen, at: Micros) {
        if seen != self.now {
            self.before = self.now;
            self.before_since = self.since;
            self.now = seen;
            self.since = at;
        }
    }

    fn at(&self, at: Micros) -> Seen {
        if at >= self.since {
            self.now
        } else if at >= self.before_since {
            self.before
        } else {
            Seen::Other
        }
    }
}

struct Foreground<'m> {
    id: ProcessId,
    /// Lent while the process waits.
    frame: Option<Frame<'m>>,
    /// The panel has taken this frame.
    sent: bool,
    pause_asked: bool,
}

pub struct Compositor<'m, P: Page, N: Notice> {
    fg: Option<Foreground<'m>>,
    /// By rank, each with its serial number and the number of its sender.
    pages: [Option<(P, u32, u32)>; RANKS],
    serial: u32,
    notices: Notices<N>,
    /// Holds a notice or a part of a page, never both at one time.
    strip: &'m mut Strip,
    /// The top rows of the last frame that was sent. No app can write it.
    saved: Option<&'m mut Strip>,
    panel: Panel,
    /// The notice in the top rows of the panel.
    top: Option<u64>,
    /// The notice in `strip`.
    painted: Option<u64>,
    seen: History,
    router: Router,
    /// A page took the last press of HOME, so its release is nobody's.
    home_taken: bool,
    /// Who was in front at the press of each button that is held.
    pressed: [Option<ProcessId>; BUTTONS],
    /// The last "not responding" page, by its serial, and its process.
    stuck: Option<(u32, ProcessId)>,
}

impl<'m, P: Page, N: Notice> Compositor<'m, P, N> {
    /// `saved` may lie in PSRAM. Only the thread that owns the panel reads and
    /// writes it, on core 0, where a flash change stops everything, so it is
    /// never touched while PSRAM cannot be read. Without it, a notice over an
    /// app that draws stays until the next frame.
    pub fn new(strip: &'m mut Strip, saved: Option<&'m mut Strip>) -> Self {
        Self {
            fg: None,
            pages: [const { None }; RANKS],
            serial: 0,
            notices: Notices::new(),
            strip,
            saved,
            panel: Panel::Nothing,
            top: None,
            painted: None,
            seen: History {
                now: Seen::Other,
                since: Micros(0),
                before: Seen::Other,
                before_since: Micros(0),
            },
            router: Router::new(),
            home_taken: false,
            pressed: [None; BUTTONS],
            stuck: None,
        }
    }

    /// A new foreground process, which draws. `Busy` while there is one.
    /// Buttons reach it once its first frame is on the panel.
    pub fn start(&mut self, id: ProcessId) -> Result<(), Error> {
        if self.fg.is_some() {
            return Err(Error::Busy);
        }
        self.fg = Some(Foreground {
            id,
            frame: None,
            sent: false,
            pause_asked: false,
        });
        Ok(())
    }

    /// The process is in `present`, or it is paused. It hands the frame back if
    /// `id` is not the foreground process or if a frame is lent already.
    pub fn lend(&mut self, id: ProcessId, frame: Frame<'m>) -> Result<(), Frame<'m>> {
        match &mut self.fg {
            Some(fg) if fg.id == id && fg.frame.is_none() => {
                fg.frame = Some(frame);
                fg.sent = false;
                Ok(())
            }
            _ => Err(frame),
        }
    }

    /// The process has ended, at any time. Returns its frame if it was lent,
    /// which is not read again. The panel keeps the last picture, unless a page
    /// was up that nothing replaces.
    pub fn end(&mut self, id: ProcessId) -> Option<Frame<'m>> {
        let fg = self.fg.take_if(|fg| fg.id == id)?;
        self.withdraw(Rank::NotResponding);
        self.router.end_app();
        fg.frame
    }

    /// Puts a page up, or lets it wait for a more urgent one. Gives it back if
    /// one of its rank is there, or if it is "not responding" and there is no
    /// process that could respond.
    pub fn show_page(&mut self, page: P) -> Result<(), P> {
        self.show_tagged(page, 0)
    }

    /// [`Compositor::show_page`] with a number of the sender, which the answer
    /// of the page names.
    pub fn show_tagged(&mut self, page: P, tag: u32) -> Result<(), P> {
        if page.rank() == Rank::NotResponding && self.fg.is_none() {
            return Err(page);
        }
        let Some(slot) = self.pages.get_mut(page.rank() as usize) else {
            return Err(page);
        };
        if slot.is_some() {
            return Err(page);
        }
        self.serial = self.serial.wrapping_add(1);
        if page.rank() == Rank::NotResponding
            && let Some(fg) = &self.fg
        {
            self.stuck = Some((self.serial, fg.id));
        }
        *slot = Some((page, self.serial, tag));
        Ok(())
    }

    /// Takes a page away without an answer.
    pub fn withdraw(&mut self, rank: Rank) {
        if let Some(slot) = self.pages.get_mut(rank as usize) {
            *slot = None;
        }
    }

    pub fn notify(&mut self, source: Source, notice: N, now: Micros) -> Result<(), Error> {
        self.notices.push(source, notice, now)
    }

    /// Whether a notice of `source` waits to go up.
    pub fn waits(&self, source: Source) -> bool {
        self.notices.waits(source)
    }

    /// Who gets a button event. It goes by what was on the panel at its time.
    pub fn button(&mut self, event: ButtonEvent) -> Option<Input> {
        let seen = self.seen.at(event.at);
        let focus = match (&self.fg, seen) {
            (Some(fg), Seen::App(id)) if fg.id == id => Focus::App,
            _ => Focus::System,
        };
        // Who the wearer saw.
        let saw = match seen {
            Seen::App(id) => Some(id),
            Seen::Page(serial) => self.stuck.filter(|&(of, _)| of == serial).map(|(_, id)| id),
            Seen::Other => None,
        };
        match self.router.route(event, focus)? {
            Routed::App(button, action) => {
                let front = self.fg.as_ref().map(|fg| fg.id);
                let process = self.of_press(event.button, action, front)?;
                Some(Input::App(process, button, action))
            }
            Routed::System(button, action) => {
                let answer = match seen {
                    Seen::Page(serial) if action == Action::Press => self.answer(serial, button),
                    _ => None,
                };
                let process = self.of_press(button, action, saw);
                if button == Button::Home {
                    if action == Action::Press {
                        self.home_taken = answer.is_some();
                    } else if self.home_taken {
                        return None;
                    }
                }
                match answer {
                    Some((rank, tag, answer)) => Some(Input::Answer(rank, tag, answer)),
                    None => (button == Button::Home).then_some(Input::Home(process, action)),
                }
            }
        }
    }

    /// The process of an event of `button`: the one in front at a press, and
    /// for the release the one of its press.
    fn of_press(
        &mut self,
        button: Button,
        action: Action,
        front: Option<ProcessId>,
    ) -> Option<ProcessId> {
        let held = self.pressed.get_mut(button as usize)?;
        match action {
            Action::Press => {
                *held = front;
                front
            }
            Action::Release => held.take(),
            Action::Repeat => *held,
        }
    }

    fn answer(&mut self, serial: u32, button: Button) -> Option<(Rank, u32, Answer)> {
        for slot in &mut self.pages {
            if let Some((page, held, tag)) = slot
                && *held == serial
            {
                let answer = page.answer(button)?;
                let (rank, tag) = (page.rank(), *tag);
                if answer != Answer::Stop {
                    *slot = None;
                }
                return Some((rank, tag, answer));
            }
        }
        None
    }

    /// Row `y` of what the panel shows, made again from the frame, the notice or
    /// the page. The panel is not read. The rows of an app are there while its
    /// frame is lent and sent, and the top rows also from the saved ones. A
    /// caller that needs every row has to ask while the process waits: all rows
    /// between two orders, or they may not fit together.
    pub fn screen_row(&self, y: usize, out: &mut Row) -> Result<(), Unavailable> {
        if y >= HEIGHT {
            return Err(Unavailable);
        }
        if y < STRIP && self.top.is_some() {
            let current = self
                .notices
                .current()
                .filter(|c| self.top == Some(c.serial));
            let notice = &current.ok_or(Unavailable)?.notice;
            out.fill(0);
            notice.paint(&mut Canvas::at(core::slice::from_mut(out), 0, y as i32));
            return Ok(());
        }
        match self.panel {
            Panel::Nothing => Err(Unavailable),
            Panel::System { surface, strips } => {
                if y >= usize::from(strips) * STRIP {
                    return Err(Unavailable);
                }
                out.fill(0);
                if let Surface::Page(serial) = surface {
                    let held = self.pages.iter().flatten().find(|held| held.1 == serial);
                    let (page, ..) = held.ok_or(Unavailable)?;
                    page.paint(&mut Canvas::at(core::slice::from_mut(out), 0, y as i32));
                }
                Ok(())
            }
            Panel::App => {
                let frame = self.fg.as_ref().filter(|fg| fg.sent);
                if let Some(frame) = frame.and_then(|fg| fg.frame.as_ref()) {
                    frame.copy_row(y, out);
                    return Ok(());
                }
                let saved = self.saved.as_deref().and_then(|saved| saved.get(y));
                *out = *saved.ok_or(Unavailable)?;
                Ok(())
            }
        }
    }

    /// When [`Compositor::next`] has something to do without another event.
    pub fn deadline(&self) -> Option<Micros> {
        self.notices.deadline()
    }

    /// What to do now, `None` to wait for an event or for the deadline. Call it
    /// until it says `None`.
    pub fn next(&mut self, now: Micros) -> Option<Order<'_, 'm, P, N>> {
        let page = self
            .pages
            .iter()
            .flatten()
            .next()
            .map(|&(_, serial, _)| serial);
        self.notices.tick(now, page.is_some());
        match page {
            Some(serial) => self.page_order(serial),
            None => self.app_order(),
        }
    }

    fn page_order(&mut self, serial: u32) -> Option<Order<'_, 'm, P, N>> {
        // The process is stopped before the first strip.
        if let Some(fg) = &mut self.fg
            && fg.frame.is_none()
        {
            if fg.pause_asked {
                return None;
            }
            fg.pause_asked = true;
            return Some(Order::Pause(fg.id));
        }
        let surface = Surface::Page(serial);
        let n = match self.panel {
            Panel::System {
                surface: up,
                strips,
            } if up == surface => strips,
            _ => 0,
        };
        if n < STRIPS {
            Some(self.strip_order(surface, n))
        } else {
            None
        }
    }

    fn app_order(&mut self) -> Option<Order<'_, 'm, P, N>> {
        let notice = self.notices.current().map(|current| current.serial);
        if let Some(fg) = &mut self.fg
            && fg.frame.is_some()
        {
            if !fg.sent {
                self.paint_notice();
                return Some(self.send(What::Frame { notice }));
            }
            if self.top != notice {
                return self.top_order(notice);
            }
            let fg = self.fg.as_mut()?;
            let frame = fg.frame.take()?;
            fg.pause_asked = false;
            return Some(Order::Resume(fg.id, frame));
        }
        // A frame that was asked for is on its way.
        let coming = self.fg.as_ref().is_some_and(|fg| fg.pause_asked);
        if !coming {
            let n = match self.panel {
                Panel::Nothing => Some(0),
                Panel::System {
                    surface: Surface::Page(_),
                    ..
                } => Some(0),
                Panel::System {
                    surface: Surface::Blank,
                    strips,
                } => (strips < STRIPS).then_some(strips),
                Panel::App => None,
            };
            if let Some(n) = n {
                return Some(self.strip_order(Surface::Blank, n));
            }
        }
        if self.top != notice {
            return self.top_order(notice);
        }
        None
    }

    /// Puts the notice into the top rows, or takes the last one away.
    fn top_order(&mut self, notice: Option<u64>) -> Option<Order<'_, 'm, P, N>> {
        if notice.is_some() {
            self.paint_notice();
            return Some(self.send(What::Top {
                notice,
                saved: false,
            }));
        }
        let frame = self.fg.as_ref().and_then(|fg| fg.frame.as_ref());
        let saved = match (frame, self.panel) {
            (Some(frame), _) => {
                copy_top(frame, self.strip);
                false
            }
            (None, Panel::App) if self.saved.is_some() => true,
            (
                None,
                Panel::System {
                    surface: Surface::Blank,
                    strips: STRIPS,
                },
            ) => {
                self.strip.as_flattened_mut().fill(0);
                false
            }
            // Nothing to put there: the next frame does it.
            _ => return None,
        };
        if !saved {
            self.painted = None;
        }
        Some(self.send(What::Top { notice, saved }))
    }

    fn strip_order(&mut self, surface: Surface, n: u8) -> Order<'_, 'm, P, N> {
        self.painted = None;
        self.strip.as_flattened_mut().fill(0);
        if let Surface::Page(serial) = surface
            && let Some((page, ..)) = self.pages.iter().flatten().find(|held| held.1 == serial)
        {
            let top = i32::from(n) * STRIP as i32;
            page.paint(&mut Canvas::at(self.strip, 0, top));
        }
        self.send(What::Strip { surface, n })
    }

    fn paint_notice(&mut self) {
        if let Some(current) = self.notices.current()
            && self.painted != Some(current.serial)
        {
            self.strip.as_flattened_mut().fill(0);
            current.notice.paint(&mut Canvas::new(self.strip));
            self.painted = Some(current.serial);
        }
    }

    fn send(&mut self, what: What) -> Order<'_, 'm, P, N> {
        Order::Send(Job { ui: self, what })
    }
}

impl<P: Page, N: Notice> Job<'_, '_, P, N> {
    /// What to send. It is always there for a job that the compositor made.
    pub fn picture(&self) -> Option<Picture<'_>> {
        let ui = &*self.ui;
        match self.what {
            What::Frame { notice } => {
                let picture = ui.fg.as_ref()?.frame.as_ref()?.picture();
                match notice {
                    Some(_) => picture.with_overlay(ui.strip),
                    None => Some(picture),
                }
            }
            What::Top { saved: true, .. } => Picture::strip(0, ui.saved.as_deref()?),
            What::Top { saved: false, .. } => Picture::strip(0, ui.strip),
            What::Strip { n, .. } => Picture::strip(usize::from(n) * STRIP, ui.strip),
        }
    }

    /// The picture is on the panel. A job that is dropped instead is handed
    /// out again.
    pub fn done(self, now: Micros) {
        let ui = self.ui;
        match self.what {
            What::Frame { notice } => {
                if let Some(fg) = &mut ui.fg {
                    fg.sent = true;
                    ui.seen.set(Seen::App(fg.id), now);
                    if let (Some(saved), Some(frame)) = (&mut ui.saved, &fg.frame) {
                        copy_top(frame, saved);
                    }
                }
                ui.panel = Panel::App;
                ui.top = notice;
                if let Some(serial) = notice {
                    ui.notices.shown(serial, now);
                }
            }
            What::Top { notice, .. } => {
                ui.top = notice;
                if let Some(serial) = notice {
                    ui.notices.shown(serial, now);
                }
            }
            What::Strip { surface, n } => {
                let strips = n.saturating_add(1);
                ui.panel = Panel::System { surface, strips };
                if n == 0 {
                    ui.top = None;
                    if let Some(fg) = &mut ui.fg {
                        fg.sent = false;
                    }
                }
                // The buttons change with the last strip: until then the wearer
                // has not seen the page, and a press was meant for the app.
                if strips == STRIPS {
                    ui.seen.set(
                        match surface {
                            Surface::Page(serial) => Seen::Page(serial),
                            Surface::Blank => Seen::Other,
                        },
                        now,
                    );
                }
            }
        }
    }
}

#[cfg(test)]
mod tests;
