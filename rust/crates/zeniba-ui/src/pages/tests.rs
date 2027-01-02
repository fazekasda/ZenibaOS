extern crate std;

use std::boxed::Box;

use zeniba_core::health::record::Reason;
use zeniba_draw::picture::{HEIGHT, High};

use super::*;

type Rows = [[u16; WIDTH]; STRIP];

/// The pixels that `words` leave, at scale 2 and the left margin.
fn plain(words: &str) -> Box<Rows> {
    let mut rows = Box::new([[0; WIDTH]; STRIP]);
    Canvas::new(&mut *rows).text(LEFT, 0, words, 2, WHITE);
    rows
}

fn block<const N: usize>(text: &str, lines: usize) -> Box<Rows> {
    let mut rows = Box::new([[0; WIDTH]; STRIP]);
    Block {
        y: 0,
        pitch: PITCH,
        scale: 2,
        lines,
        colour: WHITE,
    }
    .draw(&mut Canvas::new(&mut *rows), &Short::<N>::new(text));
    rows
}

#[test]
fn texts_are_cut_between_characters_and_say_so() {
    assert_eq!(Short::<4>::new("abcd").as_str(), "abcd");
    assert!(!Short::<4>::new("abcd").cut);
    let short = Short::<4>::new("abc€d");
    assert_eq!(short.as_str(), "abc");
    assert!(short.cut);
    let mut short = Short::<8>::new("abcdefg");
    let _ = write!(short, "hij");
    let _ = write!(short, "k");
    assert_eq!(short.as_str(), "abcdefgh");
    assert!(short.cut);
}

#[test]
fn what_does_not_fit_ends_in_three_dots() {
    // 25 cells of 12 pixels in 304.
    let long = "abcdefghijklmnopqrstuvwxyzabcd";
    assert_eq!(block::<64>(long, 1), plain("abcdefghijklmnopqrstuv..."));
    // A short line with more after it, and a text that was cut before.
    assert_eq!(block::<64>("one\ntwo", 1), plain("one..."));
    assert_eq!(block::<3>("abcd", 1), plain("abc..."));
    assert_eq!(block::<64>("one", 1), plain("one"));
    // Text of an app with control characters is only drawn.
    assert_eq!(block::<64>("\u{1b}[2J", 1), plain("\u{1b}[2J"));
}

fn whole(page: &SystemPage) -> Box<High> {
    let mut frame = Box::new([[0; WIDTH]; HEIGHT]);
    page.paint(&mut Canvas::new(&mut *frame));
    frame
}

#[test]
fn every_page_draws_itself_in_strips_and_has_its_answers() {
    let mut record = Record::new(Reason::Panic, 1);
    record.line = 77;
    record.text.push("src/main.rs planted");
    let error = SystemPage::error(
        "app",
        "ValueError",
        &"word ".repeat(100),
        "/apps/x/main.py",
        12,
    );
    let pages = [
        (
            error,
            Rank::Error,
            [Some(Answer::Restart), Some(Answer::Close)],
        ),
        (
            SystemPage::not_responding("a name that is far too long for one title line"),
            Rank::NotResponding,
            [Some(Answer::Wait), Some(Answer::Stop)],
        ),
        (
            SystemPage::Fault(record),
            Rank::Fault,
            [Some(Answer::Continue), None],
        ),
    ];
    for (page, rank, [a, b]) in pages {
        assert_eq!(page.rank(), rank);
        assert_eq!(page.answer(Button::A), a);
        assert_eq!(page.answer(Button::B), b);
        // HOME answers every page but the one of a stuck process: there it
        // ends the app.
        assert_eq!(
            page.answer(Button::Home).is_some(),
            rank != Rank::NotResponding
        );
        for button in [Button::C, Button::Up, Button::Down] {
            assert_eq!(page.answer(button), None);
        }
        let frame = whole(&page);
        for (n, part) in (0..).zip(frame.as_chunks::<STRIP>().0) {
            let mut strip = Box::new([[0; WIDTH]; STRIP]);
            page.paint(&mut Canvas::at(&mut *strip, 0, n * 40));
            assert_eq!(*strip, *part, "strip {n}");
        }
        // Text on every page, and none of it in the margins.
        assert!(frame.iter().any(|row| row.contains(&WHITE)));
        let background = frame[0][0];
        for row in frame.iter() {
            assert!(row[..LEFT as usize].iter().all(|&p| p == background));
            assert!(row[WIDTH - 2..].iter().all(|&p| p == background));
        }
    }
}

#[test]
fn a_notice_fills_its_strip() {
    let notice = SystemNotice::new("System", "first line\nsecond line\nthird");
    let mut rows = Box::new([[0; WIDTH]; STRIP]);
    notice.paint(&mut Canvas::new(&mut *rows));
    assert!(rows.iter().all(|row| row[0] == BLUE));
    assert!(rows[2..9].iter().any(|row| row.contains(&GREY)));
    assert!(rows[11..25].iter().any(|row| row.contains(&WHITE)));
    assert!(rows[26..40].iter().any(|row| row.contains(&WHITE)));
}

/// Whether `words` stand at row `y` of a page, and nothing else in their rows.
fn reads(frame: &High, y: usize, words: &str) -> bool {
    let background = frame[0][0];
    let mut rows = Box::new([[background; WIDTH]; STRIP]);
    Canvas::new(&mut *rows).text(LEFT, 0, words, 2, WHITE);
    frame[y..y + 16] == rows[..16]
}

#[test]
fn a_cut_app_name_says_so() {
    let long = "weather-station-for-the-living-room";
    let page = whole(&SystemPage::error(long, "E", "m", "f", 1));
    assert!(reads(&page, 8, "Error in weather-stati..."));
    let page = whole(&SystemPage::not_responding(long));
    assert!(reads(&page, 40, "weather-station-for-the-l"));
    assert!(reads(&page, 58, "iving-r... does not"));
    assert!(reads(&page, 76, "answer."));

    // 32 bytes hold ten characters of three bytes, which fit into one line.
    let long = "€".repeat(20);
    let page = whole(&SystemPage::error(&long, "E", "m", "f", 1));
    assert!(reads(&page, 8, "Error in €€€€€€€€€€..."));
    let page = whole(&SystemPage::not_responding(&long));
    assert!(reads(&page, 40, "€€€€€€€€€€... does not"));
    assert!(reads(&page, 58, "answer."));
}

#[test]
fn the_error_page_says_the_line_of_a_traceback() {
    let page = |text: &[u8]| match SystemPage::traceback("app", text, "Error") {
        SystemPage::Error {
            class,
            message,
            file,
            line,
            ..
        } => (
            std::string::String::from(class.as_str()),
            std::string::String::from(message.as_str()),
            std::string::String::from(file.as_str()),
            line,
        ),
        _ => panic!("not the error page"),
    };
    let said = |class: &str, message: &str, file: &str, line| {
        (class.into(), message.into(), file.into(), line)
    };
    let two = b"Traceback (most recent call last):\n  File \"main.py\", line 3, in <module>\n  \
        File \"pkg/one.py\", line 12, in f\nValueError: too: much\nof it\n";
    assert_eq!(page(two), said("ValueError", "too: much", "pkg/one.py", 12));
    // The start may be cut off, and an exception may have no message.
    let cut = b"le \"main.py\", line 3, in f\n  File \"main.py\", line 7\nKeyboardInterrupt\n";
    assert_eq!(page(cut), said("KeyboardInterrupt", "", "main.py", 7));
    let alone = b"OSError: the drive did not answer";
    assert_eq!(
        page(alone),
        said("OSError", "the drive did not answer", "", 0)
    );
    assert_eq!(page(b""), said("Error", "", "", 0));
    assert_eq!(page(b"\xff\xfe"), said("Error", "", "", 0));
}
