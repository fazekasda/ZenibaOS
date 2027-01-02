extern crate std;

use std::boxed::Box;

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
    let full = |_| false;
    assert!(!releases.send(press(AppButton::A), full), "a press is lost");
    assert!(releases.send(release(AppButton::A), full));
    assert!(releases.send(release(AppButton::B), full));
    assert!(releases.send(release(AppButton::A), full));
    let mut sent = [None; 4];
    let mut count = 0;
    let mut take = |input| {
        sent[count] = Some(input);
        count += 1;
        true
    };
    assert!(releases.send(press(AppButton::C), &mut take));
    // The newer release of A has taken the place of the older, at the end.
    let order = [
        release(AppButton::B),
        release(AppButton::A),
        press(AppButton::C),
    ];
    assert_eq!(sent, [Some(order[0]), Some(order[1]), Some(order[2]), None]);
    assert!(releases.flush(full), "nothing is left");

    // A newer release of a button replaces the one that waits.
    assert!(releases.send(release(AppButton::A), full));
    let newer = Input::App(second, AppButton::A, Action::Release);
    assert!(releases.send(newer, full));
    let mut sent = [None; 2];
    let mut count = 0;
    assert!(releases.flush(|input| {
        sent[count] = Some(input);
        count += 1;
        true
    }));
    assert_eq!(sent, [Some(newer), None]);
}

#[test]
fn a_press_of_home_is_kept_for_a_full_channel() {
    let mut ids = Generations::new();
    let (first, second) = (ids.issue(Slot::Foreground), ids.issue(Slot::Foreground));
    let home = |id, action| Input::Home(Some(id), action);
    let tap = Input::App(first, AppButton::A, Action::Release);
    let mut releases = Releases::new();
    let full = |_| false;
    assert!(releases.send(home(first, Action::Press), full));
    assert!(releases.send(tap, full));
    assert!(releases.send(home(first, Action::Release), full));
    // A newer press takes the place of the older one and of its release.
    assert!(releases.send(home(second, Action::Press), full));
    assert!(releases.send(home(second, Action::Release), full));
    let mut sent = [None; 4];
    let mut count = 0;
    assert!(releases.flush(|input| {
        sent[count] = Some(input);
        count += 1;
        true
    }));
    let order = [
        tap,
        home(second, Action::Press),
        home(second, Action::Release),
    ];
    assert_eq!(sent, [Some(order[0]), Some(order[1]), Some(order[2]), None]);
}
