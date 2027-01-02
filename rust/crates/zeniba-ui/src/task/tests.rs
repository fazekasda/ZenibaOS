extern crate std;

use std::boxed::Box;
use std::vec::Vec;

use zeniba_core::input::{Action, AppButton};
use zeniba_core::{Generations, Slot};
use zeniba_draw::picture::{HEIGHT, WIDTH};

use super::*;
use crate::frame::STRIP;

#[test]
fn a_command_that_is_refused_is_answered() {
    let mut strip = Box::new([[0; WIDTH]; STRIP]);
    let mut frame = Box::new([[0; WIDTH]; HEIGHT]);
    let mut ui = SystemUi::new(&mut strip, None);
    let mut ids = Generations::new();
    let id = ids.issue(Slot::Foreground);
    let other = ids.issue(Slot::Foreground);
    let now = Micros(1);

    // Nobody is there to not respond.
    let page = Command::Show(SystemPage::not_responding("app"), 7);
    assert!(matches!(
        carry_out(&mut ui, page),
        Some(Event::ShowRefused(Rank::NotResponding))
    ));
    assert!(carry_out(&mut ui, Command::Start(id)).is_none());
    assert!(matches!(
        carry_out(&mut ui, Command::Start(other)),
        Some(Event::StartRefused(refused)) if refused == other
    ));
    let lend = Command::Lend(other, Frame::High(&mut frame));
    let Some(Event::Returned(back)) = carry_out(&mut ui, lend) else {
        panic!("the frame of another process stays here");
    };
    assert!(carry_out(&mut ui, Command::Lend(id, back)).is_none());
    assert!(matches!(
        carry_out(&mut ui, Command::End(id)),
        Some(Event::Returned(_))
    ));
    let notice = Command::Notify(Source::System, SystemNotice::new("System", "words"), now);
    assert!(matches!(
        carry_out(&mut ui, notice),
        Some(Event::Notified(Source::System, Ok(())))
    ));
    assert!(carry_out(&mut ui, Command::Withdraw(Rank::Error)).is_none());
}

#[test]
fn only_events_of_buttons_may_be_dropped() {
    assert!(matches!(
        deliver(Input::Answer(Rank::Fault, 7, Answer::Continue)),
        Delivery::Event(Event::Answered(Rank::Fault, 7, Answer::Continue))
    ));
    let id = Generations::new().issue(Slot::Foreground);
    let app = Input::App(id, AppButton::A, Action::Press);
    for input in [app, Input::Home(None, Action::Release)] {
        assert!(matches!(deliver(input), Delivery::Input(same) if same == input));
    }
}

#[test]
fn a_release_without_room_is_kept_and_goes_first() {
    let mut ids = Generations::new();
    let (first, second) = (ids.issue(Slot::Foreground), ids.issue(Slot::Foreground));
    let press = |button| Input::App(first, button, Action::Press);
    let release = |button| Input::App(first, button, Action::Release);
    let mut releases = Releases::new();
    let (free, full) = (|_| true, |_| false);
    assert!(releases.send(press(AppButton::A), free));
    assert!(releases.send(press(AppButton::B), free));
    assert!(!releases.send(press(AppButton::C), full), "a press is lost");
    assert!(
        !releases.send(release(AppButton::C), full),
        "and its release"
    );
    assert!(releases.send(release(AppButton::A), full));
    assert!(releases.send(release(AppButton::B), full));
    // A is tapped again, by a process that has come since. The release of the
    // lost press does not take the place of the older one.
    let again = |action| Input::App(second, AppButton::A, action);
    assert!(!releases.send(again(Action::Press), full));
    assert!(!releases.send(again(Action::Release), full));
    let mut sent = [None; 4];
    let mut count = 0;
    let mut take = |input| {
        sent[count] = Some(input);
        count += 1;
        true
    };
    assert!(releases.send(press(AppButton::Up), &mut take));
    let order = [
        release(AppButton::A),
        release(AppButton::B),
        press(AppButton::Up),
    ];
    assert_eq!(sent, [Some(order[0]), Some(order[1]), Some(order[2]), None]);
    assert!(releases.flush(full), "nothing is left");
}

#[test]
fn a_press_of_home_is_kept_for_a_full_channel() {
    let mut ids = Generations::new();
    let (first, second) = (ids.issue(Slot::Foreground), ids.issue(Slot::Foreground));
    let home = |id, action| Input::Home(Some(id), action);
    let nobody = |action| Input::Home(None, action);
    let tap = |action| Input::App(first, AppButton::A, action);
    let mut releases = Releases::new();
    let (free, full) = (|_| true, |_| false);
    assert!(releases.send(tap(Action::Press), free));
    assert!(releases.send(home(first, Action::Press), full));
    assert!(releases.send(tap(Action::Release), full));
    assert!(releases.send(home(first, Action::Release), full));
    // A newer press takes the place of the older one and of its release.
    assert!(releases.send(home(second, Action::Press), full));
    assert!(releases.send(home(second, Action::Release), full));
    // One that names nobody does not.
    assert!(!releases.send(nobody(Action::Press), full));
    assert!(!releases.send(nobody(Action::Release), full));
    let mut sent = [None; 4];
    let mut count = 0;
    assert!(releases.flush(|input| {
        sent[count] = Some(input);
        count += 1;
        true
    }));
    let order = [
        tap(Action::Release),
        home(second, Action::Press),
        home(second, Action::Release),
    ];
    assert_eq!(sent, [Some(order[0]), Some(order[1]), Some(order[2]), None]);

    // The release of a press that has arrived stays, before a newer press.
    assert!(releases.send(home(first, Action::Press), free));
    assert!(releases.send(home(first, Action::Release), full));
    assert!(releases.send(home(second, Action::Press), full));
    let mut sent = [None; 3];
    let mut count = 0;
    assert!(releases.flush(|input| {
        sent[count] = Some(input);
        count += 1;
        true
    }));
    let order = [home(first, Action::Release), home(second, Action::Press)];
    assert_eq!(sent, [Some(order[0]), Some(order[1]), None]);
}

/// Presses and releases of all buttons, on a channel that is full or free at
/// random.
#[test]
fn what_arrives_of_any_sequence_of_buttons_is_whole_and_in_order() {
    const APP: [AppButton; 5] = [
        AppButton::Down,
        AppButton::Up,
        AppButton::C,
        AppButton::B,
        AppButton::A,
    ];
    let mut replaced = 0;
    for seed in 1..=500_u64 {
        let mut state = seed.wrapping_mul(0x9e37_79b9_7f4a_7c15);
        let mut random = move |below: u64| {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state % below
        };
        let mut ids = Generations::new();
        let mut releases = Releases::new();
        let (mut said, mut arrived) = (Vec::new(), Vec::new());
        // The release of each button that is held, HOME last.
        let mut held = [None; 6];
        for step in 0..400 {
            let button = random(6) as usize;
            // At the end every button is let go.
            let input = match held[button].take() {
                Some(release) => release,
                None if step >= 380 => continue,
                None => {
                    // A number of its own for each press.
                    let id = ids.issue(Slot::Foreground);
                    let named = (random(3) != 0).then_some(id);
                    let (press, release) = match APP.get(button) {
                        Some(&app) => (
                            Input::App(id, app, Action::Press),
                            Input::App(id, app, Action::Release),
                        ),
                        None => (
                            Input::Home(named, Action::Press),
                            Input::Home(named, Action::Release),
                        ),
                    };
                    held[button] = Some(release);
                    press
                }
            };
            said.push(input);
            let mut room = [0, 0, 0, 1, 2, 9][random(6) as usize];
            releases.send(input, |input| {
                let takes = room > 0;
                if takes {
                    room -= 1;
                    arrived.push(input);
                }
                takes
            });
        }
        for release in held.into_iter().flatten() {
            said.push(release);
            releases.send(release, |input| {
                arrived.push(input);
                true
            });
        }
        assert!(releases.flush(|input| {
            arrived.push(input);
            true
        }));

        // In the order of what was said.
        let mut rest = said.iter();
        for input in &arrived {
            assert!(rest.any(|said| said == input), "seed {seed}: {input:?}");
        }
        // Each button is pressed and released in turn: no release without its
        // press, and no press without its release.
        let mut down = [None; 6];
        for &input in &arrived {
            let (button, action) = match input {
                Input::App(_, button, action) => (button as usize, action),
                Input::Home(_, action) => (5, action),
                Input::Answer(..) => continue,
            };
            match action {
                Action::Press => assert_eq!(down[button].replace(input), None, "seed {seed}"),
                _ => {
                    let press = down[button].take();
                    let pair = match (press, input) {
                        (Some(Input::App(of, ..)), Input::App(id, ..)) => of == id,
                        (Some(Input::Home(of, _)), Input::Home(id, _)) => of == id,
                        _ => false,
                    };
                    assert!(pair, "seed {seed}: {input:?} after {press:?}");
                }
            }
        }
        assert_eq!(down, [None; 6], "seed {seed}");
        // A HOME that names an app is lost only to a later one that names one.
        let named = |input: &Input| matches!(input, Input::Home(Some(_), Action::Press));
        for (at, press) in said.iter().enumerate().filter(|(_, said)| named(said)) {
            if !arrived.contains(press) {
                let later = said[at + 1..].iter().filter(|said| named(said));
                assert!(
                    later.into_iter().any(|later| arrived.contains(later)),
                    "seed {seed}: {press:?}"
                );
                replaced += 1;
            }
        }
    }
    assert!(replaced > 100, "{replaced}");
}
