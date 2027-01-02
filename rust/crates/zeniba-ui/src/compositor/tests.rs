extern crate std;

use std::boxed::Box;
use std::vec::Vec;

use zeniba_core::{Generations, Slot};
use zeniba_draw::picture::{COLUMN_BYTES, HEIGHT, High, LOW_HEIGHT, LOW_WIDTH, Low, Row};

use super::*;
use crate::home_ends;
use crate::notices::{BACKGROUND_EVERY_US, Gate, SHOW_US, WAIT_US};

// An app's pixel is in 1..0x8000: which frame it is of, and its row. The
// system's pixels are 0 or from 0x8000 on.

struct TestPage {
    rank: Rank,
    colour: u16,
}

impl Page for TestPage {
    fn paint(&self, canvas: &mut Canvas<'_, WIDTH>) {
        canvas.clear(self.colour);
    }

    fn rank(&self) -> Rank {
        self.rank
    }

    fn answer(&self, button: Button) -> Option<Answer> {
        match (self.rank, button) {
            (Rank::NotResponding, Button::C) => Some(Answer::Stop),
            (Rank::NotResponding, Button::A) => Some(Answer::Wait),
            (Rank::NotResponding, Button::Home) => None,
            (_, Button::A | Button::Home) => Some(Answer::Close),
            _ => None,
        }
    }
}

struct TestNotice(u16);

impl Notice for TestNotice {
    fn paint(&self, canvas: &mut Canvas<'_, WIDTH>) {
        canvas.clear(self.0);
    }
}

type Ui<'m> = Compositor<'m, TestPage, TestNotice>;

fn app_pixel(frame: u16, row: usize) -> u16 {
    ((frame % 127 + 1) << 8) | row as u16
}

fn paint_high(frame: &mut High, n: u16) {
    for (y, row) in frame.iter_mut().enumerate() {
        row.fill(app_pixel(n, y));
    }
}

fn paint_low(frame: &mut Low, n: u16) {
    for (y, row) in frame.iter_mut().enumerate() {
        row.fill(app_pixel(n, y));
    }
}

/// What the panel shows in row `y` for the frame `(n, low)`.
fn shown_row(frame: (u16, bool), y: usize) -> u16 {
    app_pixel(frame.0, if frame.1 { y / 2 } else { y })
}

struct Screen(Box<High>);

impl Screen {
    fn new() -> Self {
        Self(Box::new([[0xffff; WIDTH]; HEIGHT]))
    }

    fn take(&mut self, picture: &Picture<'_>) {
        let mut wire = [0; 8 * COLUMN_BYTES];
        let mut x = 0;
        loop {
            let bytes = picture.columns(x, &mut wire);
            if bytes.is_empty() {
                return;
            }
            for column in bytes.chunks_exact(picture.rows() * 2) {
                for (i, pixel) in column.as_chunks::<2>().0.iter().enumerate() {
                    self.0[picture.top() + i][x] = u16::from_be_bytes(*pixel);
                }
                x += 1;
            }
        }
    }

    /// The one colour of a row.
    fn row(&self, y: usize) -> u16 {
        let row: &Row = &self.0[y];
        assert!(row.iter().all(|&pixel| pixel == row[0]), "row {y} is mixed");
        row[0]
    }

    fn all(&self, rows: core::ops::Range<usize>, colour: u16) -> bool {
        rows.into_iter().all(|y| self.row(y) == colour)
    }
}

const AT: Micros = Micros(1_000_000);

fn press(button: Button, at: Micros) -> ButtonEvent {
    ButtonEvent {
        button,
        edge: zeniba_core::input::Edge::Press,
        at,
    }
}

fn release(button: Button, at: Micros) -> ButtonEvent {
    ButtonEvent {
        button,
        edge: zeniba_core::input::Edge::Release,
        at,
    }
}

fn page(rank: Rank) -> TestPage {
    TestPage {
        rank,
        colour: 0x9000 + rank as u16,
    }
}

/// Sends the next order, which is a send. Returns its first row and rows.
fn send(ui: &mut Ui<'_>, screen: &mut Screen, now: Micros) -> (usize, usize) {
    let Some(Order::Send(job)) = ui.next(now) else {
        panic!("no send");
    };
    let picture = job.picture().unwrap();
    let part = (picture.top(), picture.rows());
    screen.take(&picture);
    job.done(now);
    part
}

fn resume<'m>(ui: &mut Ui<'m>, now: Micros) -> Frame<'m> {
    let Some(Order::Resume(_, frame)) = ui.next(now) else {
        panic!("no resume");
    };
    frame
}

fn id() -> ProcessId {
    Generations::new().issue(Slot::Foreground)
}

#[test]
fn a_notice_over_an_app_that_draws_is_one_strip_and_goes_again() {
    for low in [false, true] {
        let mut strip = Box::new([[0; WIDTH]; STRIP]);
        let mut saved = Box::new([[0; WIDTH]; STRIP]);
        let mut high = Box::new([[0; WIDTH]; HEIGHT]);
        let mut small = Box::new([[0; LOW_WIDTH]; LOW_HEIGHT]);
        let mut screen = Screen::new();
        let mut ui = Ui::new(&mut strip, Some(&mut saved));
        let id = id();
        ui.start(id).unwrap();
        let frame = if low {
            paint_low(&mut small, 1);
            Frame::Low(&mut small)
        } else {
            paint_high(&mut high, 1);
            Frame::High(&mut high)
        };
        assert!(ui.lend(id, frame).is_ok());
        assert_eq!(send(&mut ui, &mut screen, AT), (0, HEIGHT));
        // The app draws again: its frame is not the compositor's.
        match resume(&mut ui, AT) {
            Frame::High(frame) => paint_high(frame, 2),
            Frame::Low(frame) => paint_low(frame, 2),
        }
        ui.notify(Source::System, TestNotice(0xa001), AT).unwrap();
        assert_eq!(send(&mut ui, &mut screen, AT), (0, STRIP));
        assert!(screen.all(0..STRIP, 0xa001));
        assert!(ui.next(AT).is_none());
        let end = Micros(AT.0 + SHOW_US);
        assert_eq!(ui.deadline(), Some(end));
        assert_eq!(send(&mut ui, &mut screen, end), (0, STRIP));
        for y in 0..HEIGHT {
            assert_eq!(screen.row(y), shown_row((1, low), y));
        }
        assert!(ui.next(end).is_none());
    }
}

#[test]
fn a_frame_under_a_notice_and_a_page() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut high = Box::new([[0; WIDTH]; HEIGHT]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    let id = id();
    ui.start(id).unwrap();
    paint_high(&mut high, 1);
    ui.notify(Source::System, TestNotice(0xa001), AT).unwrap();
    assert!(ui.lend(id, Frame::High(&mut high)).is_ok());
    assert_eq!(send(&mut ui, &mut screen, AT), (0, HEIGHT));
    assert!(screen.all(0..STRIP, 0xa001));
    assert_eq!(screen.row(STRIP), app_pixel(1, STRIP));
    let frame = resume(&mut ui, AT);

    assert!(ui.show_page(page(Rank::NotResponding)).is_ok());
    assert!(matches!(ui.next(AT), Some(Order::Pause(_))));
    assert!(ui.next(AT).is_none());
    assert!(ui.lend(id, frame).is_ok());
    for n in 0..usize::from(STRIPS) {
        assert_eq!(send(&mut ui, &mut screen, AT), (n * STRIP, STRIP));
    }
    assert!(screen.all(0..HEIGHT, 0x9002));
    assert!(ui.next(AT).is_none());
    assert_eq!(
        ui.button(press(Button::A, AT)),
        Some(Input::Answer(Rank::NotResponding, 0, Answer::Wait))
    );
    assert_eq!(ui.button(release(Button::A, AT)), None);
    assert_eq!(send(&mut ui, &mut screen, AT), (0, HEIGHT));
    assert!(screen.all(0..STRIP, 0xa001));
    assert!(matches!(ui.next(AT), Some(Order::Resume(..))));
}

#[test]
fn buttons_change_with_the_last_strip_and_go_by_their_time() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut high = Box::new([[0; WIDTH]; HEIGHT]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    let id = id();
    ui.start(id).unwrap();
    assert!(ui.lend(id, Frame::High(&mut high)).is_ok());
    // Nothing of this process is on the panel yet.
    assert_eq!(ui.button(press(Button::B, AT)), None);
    assert_eq!(ui.button(release(Button::B, AT)), None);
    send(&mut ui, &mut screen, AT);
    assert!(ui.show_page(page(Rank::Error)).is_ok());
    for n in 0..u64::from(STRIPS) {
        assert_eq!(
            ui.button(press(Button::A, Micros(AT.0 + n))),
            Some(Input::App(id, AppButton::A, Action::Press))
        );
        assert_eq!(
            ui.button(release(Button::A, Micros(AT.0 + n))),
            Some(Input::App(id, AppButton::A, Action::Release))
        );
        send(&mut ui, &mut screen, Micros(AT.0 + n + 1));
    }
    let up = Micros(AT.0 + u64::from(STRIPS));
    // Late: from before the page was whole.
    assert_eq!(
        ui.button(press(Button::A, Micros(up.0 - 1))),
        Some(Input::App(id, AppButton::A, Action::Press))
    );
    // The app got the press, so it gets the release.
    assert_eq!(
        ui.button(release(Button::A, up)),
        Some(Input::App(id, AppButton::A, Action::Release))
    );
    assert_eq!(ui.button(press(Button::B, up)), None);
    assert_eq!(
        ui.button(press(Button::Home, up)),
        Some(Input::Answer(Rank::Error, 0, Answer::Close))
    );
    // The page took the press, so the release is nobody's.
    assert_eq!(ui.button(release(Button::Home, up)), None);
    // The page is answered and its pixels are still there: nobody's.
    assert_eq!(ui.button(press(Button::C, up)), None);
    send(&mut ui, &mut screen, up);
    assert_eq!(
        ui.button(press(Button::Down, up)),
        Some(Input::App(id, AppButton::Down, Action::Press))
    );
}

#[test]
fn pages_by_rank_and_the_end_of_a_process() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut high = Box::new([[0; WIDTH]; HEIGHT]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    let id = id();
    ui.start(id).unwrap();
    assert!(ui.start(id).is_err());
    assert!(ui.lend(id, Frame::High(&mut high)).is_ok());
    assert!(ui.show_page(page(Rank::NotResponding)).is_ok());
    assert!(ui.show_page(page(Rank::NotResponding)).is_err());
    send(&mut ui, &mut screen, AT);
    // A more urgent page starts again from the top.
    assert!(ui.show_page(page(Rank::Fault)).is_ok());
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, AT);
    }
    assert!(screen.all(0..HEIGHT, 0x9000));
    assert_eq!(
        ui.button(press(Button::A, AT)),
        Some(Input::Answer(Rank::Fault, 0, Answer::Close))
    );
    send(&mut ui, &mut screen, AT);
    assert_eq!(screen.row(0), 0x9002);
    // The process ends in the middle of its page: the screen goes blank, and
    // the frame comes back.
    assert!(ui.end(id).is_some());
    assert!(ui.end(id).is_none());
    for n in 0..usize::from(STRIPS) {
        assert_eq!(send(&mut ui, &mut screen, AT), (n * STRIP, STRIP));
    }
    assert!(screen.all(0..HEIGHT, 0));
    assert!(ui.next(AT).is_none());
}

/// Every row of the screen that the compositor can tell is the panel's.
fn told(ui: &Ui<'_>, screen: &Screen) -> usize {
    let mut row = [0; WIDTH];
    let mut rows = 0;
    for y in 0..HEIGHT {
        if ui.screen_row(y, &mut row).is_ok() {
            assert_eq!(row, screen.0[y], "row {y}");
            rows += 1;
        }
    }
    assert_eq!(ui.screen_row(HEIGHT, &mut row), Err(Unavailable));
    rows
}

#[test]
fn the_screen_is_told_without_the_panel() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut saved = Box::new([[0; WIDTH]; STRIP]);
    let mut low = Box::new([[0; LOW_WIDTH]; LOW_HEIGHT]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, Some(&mut saved));
    assert_eq!(told(&ui, &screen), 0);
    let id = id();
    ui.start(id).unwrap();
    paint_low(&mut low, 1);
    ui.notify(Source::System, TestNotice(0xa001), AT).unwrap();
    assert!(ui.lend(id, Frame::Low(&mut low)).is_ok());
    send(&mut ui, &mut screen, AT);
    assert_eq!(told(&ui, &screen), HEIGHT);
    resume(&mut ui, AT);
    // The app draws: only the notice can be told.
    assert_eq!(told(&ui, &screen), STRIP);
    let end = Micros(AT.0 + SHOW_US);
    send(&mut ui, &mut screen, end);
    assert_eq!(told(&ui, &screen), STRIP);
    assert!(ui.show_page(page(Rank::Fault)).is_ok());
    assert!(matches!(ui.next(end), Some(Order::Pause(_))));
    ui.end(id);
    send(&mut ui, &mut screen, end);
    assert_eq!(told(&ui, &screen), STRIP);
    for _ in 1..STRIPS {
        send(&mut ui, &mut screen, end);
    }
    assert_eq!(told(&ui, &screen), HEIGHT);
}

#[test]
fn stop_keeps_the_page_until_the_end() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut high = Box::new([[0; WIDTH]; HEIGHT]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    // No process, so none that could respond.
    assert!(ui.show_page(page(Rank::NotResponding)).is_err());
    let id = id();
    ui.start(id).unwrap();
    assert!(ui.lend(id, Frame::High(&mut high)).is_ok());
    assert!(ui.show_page(page(Rank::NotResponding)).is_ok());
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, AT);
    }
    for _ in 0..2 {
        assert_eq!(
            ui.button(press(Button::C, AT)),
            Some(Input::Answer(Rank::NotResponding, 0, Answer::Stop))
        );
    }
    assert!(ui.next(AT).is_none());
    assert!(ui.end(id).is_some());
    assert_eq!(send(&mut ui, &mut screen, AT), (0, STRIP));
}

#[test]
fn a_process_that_starts_under_a_page_leaves_it_answerable() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut high = Box::new([[0; WIDTH]; HEIGHT]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    assert!(ui.show_page(page(Rank::Fault)).is_ok());
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, AT);
    }
    let id = id();
    ui.start(id).unwrap();
    assert!(matches!(ui.next(AT), Some(Order::Pause(_))));
    assert!(ui.lend(id, Frame::High(&mut high)).is_ok());
    assert!(ui.next(AT).is_none());
    assert_eq!(
        ui.button(press(Button::A, AT)),
        Some(Input::Answer(Rank::Fault, 0, Answer::Close))
    );
    assert_eq!(send(&mut ui, &mut screen, AT), (0, HEIGHT));
    // HOME without a page is the system's, press and release.
    assert_eq!(
        ui.button(press(Button::Home, AT)),
        Some(Input::Home(Some(id), Action::Press))
    );
    assert_eq!(
        ui.button(release(Button::Home, AT)),
        Some(Input::Home(Some(id), Action::Release))
    );
}

#[test]
fn a_late_press_does_not_reach_the_next_process() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut high = Box::new([[0; WIDTH]; HEIGHT]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    let mut ids = Generations::new();
    let first = ids.issue(Slot::Foreground);
    let second = ids.issue(Slot::Foreground);
    ui.start(first).unwrap();
    assert!(ui.lend(first, Frame::High(&mut high)).is_ok());
    send(&mut ui, &mut screen, AT);
    let frame = ui.end(first).unwrap();
    ui.start(second).unwrap();
    // Pressed while the first process's picture was up.
    let then = Micros(AT.0 + 1);
    assert_eq!(ui.button(press(Button::A, then)), None);
    assert_eq!(ui.button(release(Button::A, then)), None);
    assert!(ui.lend(second, frame).is_ok());
    let later = Micros(AT.0 + 2);
    send(&mut ui, &mut screen, later);
    assert_eq!(ui.button(press(Button::A, then)), None);
    assert_eq!(ui.button(release(Button::A, then)), None);
    assert_eq!(
        ui.button(press(Button::A, later)),
        Some(Input::App(second, AppButton::A, Action::Press))
    );
}

#[test]
fn a_notice_that_never_got_on_the_panel_still_ages() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, AT);
    }
    ui.notify(Source::System, TestNotice(0xa001), AT).unwrap();
    // Chosen, and not sent before a page comes.
    assert!(matches!(ui.next(AT), Some(Order::Send(_))));
    assert!(ui.show_page(page(Rank::Fault)).is_ok());
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, AT);
    }
    let late = Micros(AT.0 + WAIT_US);
    assert_eq!(ui.deadline(), Some(late));
    assert!(ui.next(late).is_none());
    assert_eq!(ui.deadline(), None);
    ui.button(press(Button::A, late));
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, late);
    }
    assert!(ui.next(late).is_none());
    assert!(screen.all(0..HEIGHT, 0));
}

#[test]
fn an_ended_app_leaves_its_picture() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut saved = Box::new([[0; WIDTH]; STRIP]);
    let mut high = Box::new([[0; WIDTH]; HEIGHT]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, Some(&mut saved));
    let id = id();
    ui.start(id).unwrap();
    paint_high(&mut high, 1);
    assert!(ui.lend(id, Frame::High(&mut high)).is_ok());
    send(&mut ui, &mut screen, AT);
    assert!(ui.end(id).is_some());
    assert!(ui.next(AT).is_none());
    assert_eq!(ui.button(press(Button::A, AT)), None);
    ui.notify(Source::System, TestNotice(0xa001), AT).unwrap();
    send(&mut ui, &mut screen, AT);
    send(&mut ui, &mut screen, Micros(AT.0 + SHOW_US));
    for y in 0..HEIGHT {
        assert_eq!(screen.row(y), app_pixel(1, y));
    }
}

#[test]
fn notices_have_limits_and_times() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, AT);
    }
    assert!(ui.show_page(page(Rank::Fault)).is_ok());
    for n in 0..3 {
        ui.notify(Source::System, TestNotice(0xa000 + n), AT)
            .unwrap();
    }
    assert_eq!(
        ui.notify(Source::System, TestNotice(0xa003), AT),
        Err(Error::Busy)
    );
    ui.notify(Source::Background0, TestNotice(0xb000), AT)
        .unwrap();
    // One waits already.
    assert_eq!(
        ui.notify(Source::Background0, TestNotice(0xb001), AT),
        Err(Error::Busy)
    );
    // Under a page they wait, and the wait ends.
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, AT);
    }
    assert!(ui.next(AT).is_none());
    assert_eq!(ui.deadline(), Some(Micros(AT.0 + WAIT_US)));
    ui.button(press(Button::A, AT));
    let late = Micros(AT.0 + WAIT_US);
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, late);
    }
    assert!(ui.next(late).is_none());
    assert_eq!(ui.deadline(), None);
    // Too soon after the last one that was accepted, then not.
    ui.notify(Source::Background1, TestNotice(0xb002), late)
        .unwrap();
    send(&mut ui, &mut screen, late);
    assert_eq!(
        ui.notify(Source::Background1, TestNotice(0xb003), late),
        Err(Error::Busy)
    );
    let later = Micros(late.0 + crate::BACKGROUND_EVERY_US);
    ui.notify(Source::Background1, TestNotice(0xb004), later)
        .unwrap();
}

/// xorshift64.
struct Random(u64);

impl Random {
    fn below(&mut self, n: u64) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0 % n
    }
}

/// Whose pixels a strip of the panel holds.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Part {
    /// Nothing was sent there yet.
    Unsent,
    /// A frame: its number and whether it is in the low resolution.
    App((u16, bool)),
    /// A page, by its colour, which no other page has.
    Page(u16),
    Blank,
    Notice(u16),
}

/// The model of the other side: the process, its memory and the panel.
struct World<'m> {
    screen: Screen,
    now: Micros,
    ids: Generations,
    process: Option<ProcessId>,
    /// The memory that is not lent.
    high: Option<&'m mut High>,
    low: Option<&'m mut Low>,
    pause_asked: bool,
    frames: u16,
    /// The frame that was lent last.
    lent: (u16, bool),
    strips: [Part; STRIPS as usize],
    /// The page that is whole on the panel: its serial number and colour.
    up: Option<(u32, u16)>,
    /// From when on the panel showed which process's frame, or none.
    shown: Vec<(Micros, Option<ProcessId>)>,
    /// The process has had a frame on the panel.
    seen: bool,
}

impl<'m> World<'m> {
    fn put_back(&mut self, frame: Frame<'m>) {
        match frame {
            Frame::High(frame) => self.high = Some(frame),
            Frame::Low(frame) => self.low = Some(frame),
        }
    }

    fn lend(&mut self, ui: &mut Ui<'m>, random: &mut Random) {
        let Some(id) = self.process else { return };
        // Neither is taken out while the frame is lent.
        if self.high.is_none() || self.low.is_none() {
            return;
        }
        let low = random.below(2) == 0;
        self.frames = self.frames.wrapping_add(1);
        let frame = if low {
            let Some(memory) = self.low.take() else {
                return;
            };
            paint_low(memory, self.frames);
            Frame::Low(memory)
        } else {
            let Some(memory) = self.high.take() else {
                return;
            };
            paint_high(memory, self.frames);
            Frame::High(memory)
        };
        self.lent = (self.frames, low);
        self.pause_asked = false;
        assert!(ui.lend(id, frame).is_ok());
    }

    /// Carries out one order. `false` if there was none.
    fn step(&mut self, ui: &mut Ui<'m>) -> bool {
        match ui.next(self.now) {
            None => return false,
            Some(Order::Pause(id)) => {
                assert_eq!(Some(id), self.process);
                assert!(!self.pause_asked);
                self.pause_asked = true;
            }
            Some(Order::Resume(id, frame)) => {
                assert_eq!(Some(id), self.process);
                self.put_back(frame);
            }
            Some(Order::Send(job)) => {
                let notice = job.ui.notices.current().map(|current| current.notice.0);
                match job.what {
                    What::Frame { notice: over } => {
                        assert!(
                            job.ui.pages.iter().all(Option::is_none),
                            "a frame over a page"
                        );
                        assert_eq!(over.is_some(), notice.is_some());
                        self.strips = [Part::App(self.lent); STRIPS as usize];
                        if let Some(colour) = notice {
                            self.strips[0] = Part::Notice(colour);
                        }
                        self.up = None;
                        self.shown.push((self.now, self.process));
                        self.seen = true;
                    }
                    What::Top { notice: over, .. } => {
                        self.strips[0] = match (over, notice, self.strips[1]) {
                            (Some(_), Some(colour), _) => Part::Notice(colour),
                            (None, _, Part::App(frame)) => Part::App(frame),
                            (None, _, _) => Part::Blank,
                            _ => panic!("a notice that is not the current one"),
                        };
                    }
                    What::Strip { surface, n } => {
                        let part = match surface {
                            Surface::Blank => Part::Blank,
                            Surface::Page(serial) => {
                                let held = job.ui.pages.iter().flatten();
                                let page = held.into_iter().find(|held| held.1 == serial);
                                Part::Page(page.unwrap().0.colour)
                            }
                        };
                        self.strips[usize::from(n)] = part;
                        if n == 0 {
                            self.up = None;
                        }
                        if n + 1 == STRIPS {
                            // While a frame is awaited, a notice may go up over
                            // a blank screen that is not finished. It stays.
                            let mut whole = self.strips;
                            if surface == Surface::Blank && matches!(whole[0], Part::Notice(_)) {
                                assert!(job.ui.top.is_some());
                                whole[0] = part;
                            }
                            assert_eq!(whole, [part; STRIPS as usize]);
                            if let (Surface::Page(serial), Part::Page(colour)) = (surface, part) {
                                self.up = Some((serial, colour));
                            }
                            self.shown.push((self.now, None));
                        }
                    }
                }
                let picture = job.picture().unwrap();
                self.screen.take(&picture);
                job.done(self.now);
                self.check(ui);
            }
        }
        true
    }

    /// The panel holds what the model says, and a page that is up is whole.
    fn check(&self, ui: &Ui<'m>) {
        for (k, &part) in self.strips.iter().enumerate() {
            for y in k * STRIP..(k + 1) * STRIP {
                let colour = match part {
                    Part::Unsent => 0xffff,
                    Part::App(frame) => shown_row(frame, y),
                    Part::Page(colour) | Part::Notice(colour) => colour,
                    Part::Blank => 0,
                };
                assert_eq!(self.screen.row(y), colour, "row {y} of {part:?}");
            }
        }
        if let Some((serial, colour)) = self.up
            && ui.pages.iter().flatten().any(|held| held.1 == serial)
        {
            assert_eq!(self.strips, [Part::Page(colour); STRIPS as usize]);
        }
    }

    /// The process whose frame was on the panel at `at`.
    fn shown_at(&self, at: Micros) -> Option<ProcessId> {
        let before = self.shown.iter().rev().find(|&&(since, _)| since <= at);
        before.and_then(|&(_, process)| process)
    }

    /// A button event at `at`, which may lie back.
    fn button(&self, ui: &mut Ui<'m>, event: ButtonEvent) {
        if let Some(Input::App(process, _, Action::Press)) = ui.button(event) {
            assert_eq!(Some(process), self.process);
            assert_eq!(self.shown_at(event.at), self.process);
        }
    }
}

#[test]
fn any_order_of_events() {
    for seed in 1..=32 {
        let mut strip = Box::new([[0; WIDTH]; STRIP]);
        let mut saved = Box::new([[0; WIDTH]; STRIP]);
        let mut high = Box::new([[0; WIDTH]; HEIGHT]);
        let mut low = Box::new([[0; LOW_WIDTH]; LOW_HEIGHT]);
        let mut random = Random(seed * 0x9e37_79b9);
        let mut world = World {
            screen: Screen::new(),
            now: AT,
            ids: Generations::new(),
            process: None,
            high: Some(&mut high),
            low: Some(&mut low),
            pause_asked: false,
            frames: 0,
            lent: (0, false),
            strips: [Part::Unsent; STRIPS as usize],
            up: None,
            shown: Vec::new(),
            seen: false,
        };
        let saved = (seed % 4 != 0).then_some(&mut *saved);
        let mut ui = Ui::new(&mut strip, saved);
        let mut pages = 0;
        for _ in 0..600 {
            world.now.0 += random.below(100_000);
            let ranks = [Rank::Fault, Rank::Error, Rank::NotResponding];
            let rank = ranks[random.below(3) as usize];
            match random.below(12) {
                0 => {
                    if world.process.is_none() {
                        let id = world.ids.issue(Slot::Foreground);
                        ui.start(id).unwrap();
                        world.process = Some(id);
                        world.seen = false;
                    }
                }
                1 => {
                    if let Some(id) = world.process.take() {
                        if let Some(frame) = ui.end(id) {
                            world.put_back(frame);
                        }
                        world.pause_asked = false;
                    }
                }
                2 => world.lend(&mut ui, &mut random),
                3 => {
                    pages += 1;
                    let _ = ui.show_page(TestPage {
                        rank,
                        colour: 0x9000 + pages,
                    });
                }
                4 => ui.withdraw(rank),
                5 => {
                    let sources = [Source::System, Source::Background0, Source::Background1];
                    let source = sources[random.below(3) as usize];
                    let colour = 0xa000 + random.below(64) as u16;
                    let _ = ui.notify(source, TestNotice(colour), world.now);
                }
                6 => {
                    let button = Button::ALL[random.below(6) as usize];
                    // Half of the events are handled late, up to two seconds.
                    let late = random.below(2) * random.below(2_000_000);
                    let at = Micros(world.now.0.saturating_sub(late));
                    let event = if random.below(2) == 0 {
                        press(button, at)
                    } else {
                        release(button, at)
                    };
                    world.button(&mut ui, event);
                }
                7 => world.now.0 += SHOW_US,
                _ => {
                    world.step(&mut ui);
                }
            }
        }
        // The wearer answers what is up, and everything has its time: every wait
        // ends, and the panel shows the app's frame and nothing else.
        for _ in 0..16 {
            let mut steps = 0;
            while world.step(&mut ui) {
                steps += 1;
                assert!(steps < 64, "it does not come to rest");
            }
            if world.pause_asked {
                world.lend(&mut ui, &mut random);
            } else {
                world.button(&mut ui, press(Button::A, world.now));
                world.button(&mut ui, release(Button::A, world.now));
            }
            world.now.0 += WAIT_US;
        }
        assert!(ui.pages.iter().all(Option::is_none), "a page has no answer");
        assert!(!world.pause_asked);
        assert!(
            world.high.is_some() && world.low.is_some(),
            "a frame is held"
        );
        assert_eq!(ui.deadline(), None);
        if world.process.is_some() && world.seen && seed % 4 != 0 {
            assert_eq!(world.strips, [Part::App(world.lent); STRIPS as usize]);
        }
    }
}

#[test]
fn an_input_names_who_was_in_front_at_its_press() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut high = Box::new([[0; WIDTH]; HEIGHT]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    let mut ids = Generations::new();
    let first = ids.issue(Slot::Foreground);
    let second = ids.issue(Slot::Foreground);
    ui.start(first).unwrap();
    assert!(ui.lend(first, Frame::High(&mut high)).is_ok());
    send(&mut ui, &mut screen, AT);
    assert_eq!(
        ui.button(press(Button::A, AT)),
        Some(Input::App(first, AppButton::A, Action::Press))
    );
    assert_eq!(
        ui.button(press(Button::Home, AT)),
        Some(Input::Home(Some(first), Action::Press))
    );
    ui.end(first);
    ui.start(second).unwrap();
    // The release of an app that ended is nobody's.
    assert_eq!(ui.button(release(Button::A, AT)), None);
    assert_eq!(
        ui.button(release(Button::Home, AT)),
        Some(Input::Home(Some(first), Action::Release))
    );
}

#[test]
fn an_answer_names_its_page_and_home_does_not_answer_a_stuck_process() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut high = Box::new([[0; WIDTH]; HEIGHT]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    let id = id();
    ui.start(id).unwrap();
    assert!(ui.lend(id, Frame::High(&mut high)).is_ok());
    assert!(ui.show_tagged(page(Rank::NotResponding), 41).is_ok());
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, AT);
    }
    // HOME is no answer here: it goes on, to end the process.
    assert_eq!(
        ui.button(press(Button::Home, AT)),
        Some(Input::Home(Some(id), Action::Press))
    );
    assert_eq!(
        ui.button(release(Button::Home, AT)),
        Some(Input::Home(Some(id), Action::Release))
    );
    assert_eq!(
        ui.button(press(Button::A, AT)),
        Some(Input::Answer(Rank::NotResponding, 41, Answer::Wait))
    );
}

#[test]
fn a_notice_that_the_gate_takes_is_not_refused_later() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut screen = Screen::new();
    let mut taken = 0;
    for seed in 1..=64_u64 {
        let mut state = seed.wrapping_mul(0x9e37_79b9_7f4a_7c15);
        let mut random = move |below: u64| {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state % below
        };
        let mut ui = Ui::new(&mut strip, None);
        let gate = Gate::new();
        let mut now = Micros(1_000_000);
        // Taken and not yet at the compositor, and whether one waited there.
        let (mut under_way, mut waited) = (None, false);
        for _ in 0..300 {
            now = Micros(now.0 + random(4_000_000));
            match random(6) {
                0 if under_way.is_none() => under_way = gate.take(now),
                1 => {
                    if let Some(at) = under_way.take() {
                        let pushed = ui.notify(Source::Background0, TestNotice(1), at);
                        assert_eq!(pushed, Ok(()), "seed {seed}");
                        taken += 1;
                    }
                }
                2 => {
                    let _ = ui.show_page(page(Rank::Fault));
                }
                3 => ui.withdraw(Rank::Fault),
                _ => {
                    while let Some(Order::Send(job)) = ui.next(now) {
                        screen.take(&job.picture().unwrap());
                        job.done(now);
                    }
                }
            }
            // As the screen task watches it, after each step.
            let waits = ui.waits(Source::Background0);
            if waited && !waits {
                gate.left();
            }
            waited = waits;
        }
    }
    assert!(taken > 200, "{taken}");
}

/// HOME on an error page, after A has asked for the app again: until a picture
/// of the new process is on the panel, the wearer has not seen it.
#[test]
fn home_at_an_error_page_never_names_the_process_that_replaces_it() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut high = Box::new([[0; WIDTH]; HEIGHT]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    assert!(ui.show_tagged(page(Rank::Error), 1).is_ok());
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, AT);
    }
    assert_eq!(
        ui.button(press(Button::A, AT)),
        Some(Input::Answer(Rank::Error, 1, Answer::Close))
    );
    let new = id();
    ui.start(new).unwrap();
    assert!(ui.lend(new, Frame::High(&mut high)).is_ok());
    // The page is still on the panel while the first frame is under way.
    let later = Micros(AT.0 + 10);
    assert!(matches!(ui.next(later), Some(Order::Send(_))));
    assert_eq!(
        ui.button(press(Button::Home, later)),
        Some(Input::Home(None, Action::Press))
    );
    ui.button(release(Button::Home, later));
    let shown = Micros(AT.0 + 20);
    send(&mut ui, &mut screen, shown);
    // Handled late, it is still the press at the page.
    assert_eq!(
        ui.button(press(Button::Home, later)),
        Some(Input::Home(None, Action::Press))
    );
    ui.button(release(Button::Home, later));
    assert_eq!(
        ui.button(press(Button::Home, shown)),
        Some(Input::Home(Some(new), Action::Press))
    );
}

/// HOME with no app in front, handled after a load that failed at once has put
/// its page up.
#[test]
fn an_old_home_does_not_reach_a_newer_page() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    let up = Micros(AT.0 + 10);
    assert!(ui.show_tagged(page(Rank::Error), 1).is_ok());
    for _ in 0..STRIPS {
        send(&mut ui, &mut screen, up);
    }
    assert_eq!(
        ui.button(press(Button::Home, AT)),
        Some(Input::Home(None, Action::Press))
    );
    assert_eq!(
        ui.button(release(Button::Home, up)),
        Some(Input::Home(None, Action::Release))
    );
    assert_eq!(
        ui.button(press(Button::Home, up)),
        Some(Input::Answer(Rank::Error, 1, Answer::Close))
    );
}

/// What the wearer can see, as the model knows it from the pixels of the panel.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Sight {
    Nothing,
    App(ProcessId),
    /// A page by its number, and the process of a "not responding" one.
    Page(u32, Option<ProcessId>),
}

/// Pages, starts, ends and buttons that are handled late, in any order. No HOME
/// and no answer reaches a process or a page that was not on the panel at the
/// press.
#[test]
fn an_input_never_reaches_what_was_not_seen_at_its_press() {
    const APP: u16 = 0x1000;
    const PAGE: u16 = 0x9000;
    let (mut from_app, mut from_stuck, mut answers) = (0, 0, 0);
    for seed in 1..=200_u64 {
        let mut random = Random(seed.wrapping_mul(0x9e37_79b9_7f4a_7c15));
        let mut strip = Box::new([[0; WIDTH]; STRIP]);
        let mut high = Box::new([[0; WIDTH]; HEIGHT]);
        let mut held = Some(&mut *high);
        let mut screen = Screen::new();
        let mut ui = Ui::new(&mut strip, None);
        let mut ids = Generations::new();
        let mut processes = Vec::new();
        let mut fg = None;
        // The number of a page is its place here, plus one.
        let mut pages: Vec<Option<ProcessId>> = Vec::new();
        let mut sights = Vec::from([(Micros(0), Sight::Nothing)]);
        let mut home = None;
        let mut now = AT;
        for _ in 0..600 {
            now.0 += 1 + random.below(50_000);
            let ranks = [Rank::Fault, Rank::Error, Rank::NotResponding];
            let rank = ranks[random.below(3) as usize];
            match random.below(12) {
                0 if fg.is_none() => {
                    let new = ids.issue(Slot::Foreground);
                    ui.start(new).unwrap();
                    processes.push(new);
                    fg = Some(new);
                }
                1 => {
                    if let Some(old) = fg.take()
                        && let Some(Frame::High(frame)) = ui.end(old)
                    {
                        held = Some(frame);
                    }
                }
                2 => {
                    if let Some(id) = fg
                        && let Some(frame) = held.take()
                    {
                        let colour = APP + processes.len() as u16;
                        frame.iter_mut().for_each(|row| row.fill(colour));
                        if let Err(Frame::High(frame)) = ui.lend(id, Frame::High(frame)) {
                            held = Some(frame);
                        }
                    }
                }
                3 => {
                    let number = pages.len() as u32 + 1;
                    let shown = TestPage {
                        rank,
                        colour: PAGE + number as u16,
                    };
                    if ui.show_tagged(shown, number).is_ok() {
                        pages.push(fg.filter(|_| rank == Rank::NotResponding));
                    }
                }
                4 => ui.withdraw(rank),
                5 | 6 => {
                    // Often handled late.
                    let late = random.below(3) * random.below(100_000);
                    let at = Micros(now.0 - late.min(now.0));
                    let button = [Button::Home, Button::A][random.below(2) as usize];
                    let index = sights.iter().rposition(|&(since, _)| since <= at).unwrap();
                    let sight = sights[index].1;
                    let pressed = random.below(2) == 0;
                    let event = if pressed {
                        press(button, at)
                    } else {
                        release(button, at)
                    };
                    match ui.button(event) {
                        Some(Input::Home(process, Action::Press)) => {
                            home = process;
                            // What the supervisor does with it.
                            let last = processes.last().copied();
                            if home_ends(process, fg, last) {
                                assert!(process.is_some(), "seed {seed}");
                                if let Some(old) = fg.take_if(|fg| Some(*fg) == process) {
                                    if let Some(Frame::High(frame)) = ui.end(old) {
                                        held = Some(frame);
                                    }
                                } else {
                                    ui.withdraw(Rank::Fault);
                                    ui.withdraw(Rank::Error);
                                }
                            }
                            assert!(!home_ends(None, fg, last), "seed {seed}");
                            match sight {
                                Sight::App(id) => {
                                    // The compositor keeps the two last things
                                    // that were seen. It names nobody before.
                                    if index + 2 >= sights.len() {
                                        assert_eq!(process, Some(id), "seed {seed}");
                                        from_app += 1;
                                    } else {
                                        assert_eq!(process, None, "seed {seed}");
                                    }
                                }
                                Sight::Page(_, about) => {
                                    assert!(process.is_none() || process == about, "seed {seed}");
                                    from_stuck += u32::from(process.is_some());
                                }
                                Sight::Nothing => assert_eq!(process, None, "seed {seed}"),
                            }
                        }
                        Some(Input::Home(process, Action::Release)) => {
                            assert!(process.is_none() || process == home, "seed {seed}");
                        }
                        Some(Input::Answer(_, number, _)) => {
                            assert!(pressed, "seed {seed}");
                            assert!(
                                matches!(sight, Sight::Page(seen, _) if seen == number),
                                "seed {seed}: {number} answered at {sight:?}"
                            );
                            answers += 1;
                        }
                        Some(Input::App(process, ..)) if pressed => {
                            assert_eq!(sight, Sight::App(process), "seed {seed}");
                        }
                        _ => {}
                    }
                }
                _ => match ui.next(now) {
                    Some(Order::Send(job)) => {
                        screen.take(&job.picture().unwrap());
                        job.done(now);
                        // A part of a picture is not seen as a new thing.
                        let colour = screen.0[0][0];
                        if screen.0.iter().flatten().all(|&pixel| pixel == colour) {
                            let sight = if colour > PAGE {
                                let number = u32::from(colour - PAGE);
                                Sight::Page(number, pages[number as usize - 1])
                            } else if colour > APP {
                                Sight::App(processes[usize::from(colour - APP) - 1])
                            } else {
                                Sight::Nothing
                            };
                            if sights.last().is_some_and(|&(_, last)| last != sight) {
                                sights.push((now, sight));
                            }
                        }
                    }
                    Some(Order::Resume(_, Frame::High(frame))) => held = Some(frame),
                    _ => {}
                },
            }
        }
    }
    assert!(
        from_app > 100 && from_stuck > 20 && answers > 100,
        "{from_app} {from_stuck} {answers}"
    );
}

/// The gate's clock is 32 bits of milliseconds, and its time 0 is a time.
#[test]
fn the_gate_counts_its_limit_over_the_wrap() {
    const WRAP: u64 = (1 << 32) * 1000;
    let gate = Gate::new();
    assert_eq!(gate.take(Micros(WRAP)), Some(Micros(WRAP)));
    gate.left();
    assert_eq!(gate.take(Micros(WRAP + BACKGROUND_EVERY_US - 1_000)), None);
    assert!(gate.take(Micros(WRAP + BACKGROUND_EVERY_US)).is_some());
}

/// An app that says a notice at every tick of its 10 s loop, with the screen
/// task handling each one later than the last.
#[test]
fn a_notice_every_ten_seconds_is_never_refused_when_it_was_taken() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    let gate = Gate::new();
    let mut waited = false;
    let mut taken = 0;
    for tick in 0..100_u64 {
        // The tick comes a little after its time, by more or less.
        let now = Micros(1_000 + tick * 10_000_000 + tick % 7 * 700);
        let Some(at) = gate.take(now) else { continue };
        taken += 1;
        let handled = Micros(now.0 + 100_000 - tick * 900);
        assert_eq!(
            ui.notify(Source::Background0, TestNotice(1), at),
            Ok(()),
            "tick {tick}"
        );
        while let Some(Order::Send(job)) = ui.next(handled) {
            screen.take(&job.picture().unwrap());
            job.done(handled);
        }
        let waits = ui.waits(Source::Background0);
        waited |= waits;
        if !waits {
            gate.left();
        }
    }
    assert!(taken > 60, "{taken}, {waited}");
}

/// A loop of 10 s whose one tick is a little late and the next on time, which
/// is then less than 10 s after it.
#[test]
fn a_tick_in_time_after_a_late_one_is_accepted() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut screen = Screen::new();
    let mut ui = Ui::new(&mut strip, None);
    let gate = Gate::new();
    let late = Micros(523_000);
    let at = gate.take(late).unwrap();
    assert_eq!(ui.notify(Source::Background0, TestNotice(1), at), Ok(()));
    while let Some(Order::Send(job)) = ui.next(late) {
        screen.take(&job.picture().unwrap());
        job.done(late);
    }
    gate.left();
    let soon = Micros(late.0 + BACKGROUND_EVERY_US - 1_000);
    assert_eq!(gate.take(soon), None);
    assert_eq!(
        ui.notify(Source::Background0, TestNotice(2), soon),
        Err(Error::Busy)
    );
    let timely = Micros(10_522_000);
    let at = gate.take(timely).unwrap();
    assert_eq!(ui.notify(Source::Background0, TestNotice(2), at), Ok(()));
}
