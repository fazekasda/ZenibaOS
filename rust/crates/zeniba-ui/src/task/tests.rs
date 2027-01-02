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
    let page = Command::Show(SystemPage::not_responding("app"));
    assert!(matches!(
        carry_out(&mut ui, page, now),
        Some(Event::ShowRefused(Rank::NotResponding))
    ));
    assert!(carry_out(&mut ui, Command::Start(id), now).is_none());
    assert!(matches!(
        carry_out(&mut ui, Command::Start(other), now),
        Some(Event::StartRefused(refused)) if refused == other
    ));
    let lend = Command::Lend(other, Frame::High(&mut frame));
    let Some(Event::Returned(back)) = carry_out(&mut ui, lend, now) else {
        panic!("the frame of another process stays here");
    };
    assert!(carry_out(&mut ui, Command::Lend(id, back), now).is_none());
    assert!(matches!(
        carry_out(&mut ui, Command::End(id), now),
        Some(Event::Returned(_))
    ));
    let notice = Command::Notify(Source::System, SystemNotice::new("System", "words"));
    assert!(matches!(
        carry_out(&mut ui, notice, now),
        Some(Event::Notified(Source::System, Ok(())))
    ));
    assert!(carry_out(&mut ui, Command::Withdraw(Rank::Error), now).is_none());
}

#[test]
fn only_events_of_buttons_may_be_dropped() {
    assert!(matches!(
        deliver(Input::Answer(Rank::Fault, Answer::Continue)),
        Delivery::Event(Event::Answered(Rank::Fault, Answer::Continue))
    ));
    let app = Input::App(AppButton::A, Action::Press);
    for input in [app, Input::Home(Action::Release)] {
        assert!(matches!(deliver(input), Delivery::Input(same) if same == input));
    }
}

#[test]
fn a_release_without_room_is_kept_and_goes_first() {
    let press = |button| Input::App(button, Action::Press);
    let release = |button| Input::App(button, Action::Release);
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
    let order = [
        release(AppButton::A),
        release(AppButton::B),
        press(AppButton::C),
    ];
    assert_eq!(sent, [Some(order[0]), Some(order[1]), Some(order[2]), None]);
    assert!(releases.flush(full), "nothing is left");
}
