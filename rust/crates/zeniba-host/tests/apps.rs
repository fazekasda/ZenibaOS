//! Runs each app of `tests/apps` as the badge would and compares what it
//! writes with `expected.txt`. `script.txt` says what happens to it. Only a
//! folder with `error.txt` may end with an error, which is that text.

#![allow(clippy::panic, reason = "a test fails by panicking")]

use std::fs;
use std::path::Path;

use zeniba_host::sim::{Sim, script};

#[test]
fn every_app_writes_what_it_is_expected_to() {
    let apps = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/apps");
    let mut folders: Vec<_> = match fs::read_dir(&apps) {
        Ok(found) => found.filter_map(|entry| Some(entry.ok()?.path())).collect(),
        Err(error) => panic!("{error}"),
    };
    folders.sort();
    assert!(folders.len() > 1);
    let mut failed = Vec::new();
    for folder in folders {
        let read = |name| fs::read_to_string(folder.join(name)).unwrap_or_default();
        let steps = script(&read("script.txt"));
        let run = steps.and_then(|steps| Ok(Sim::new(&folder)?.run(&steps)));
        let (written, error) = match run {
            Ok(run) => (run.written, run.error.unwrap_or_default()),
            Err(error) => (String::new(), error),
        };
        if written != read("expected.txt") || error != read("error.txt").trim_end() {
            let folder = folder.display();
            failed.push(format!("== {folder}\n{written}error: {error}\n"));
        }
    }
    assert!(failed.is_empty(), "{}", failed.join(""));
}

/// The two test apps of `rust/apps`, which are also the first examples for
/// authors: `hello` in front and `ticker` behind it.
#[test]
fn hello_talks_to_ticker() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let steps = "250 press a\n260 release a\n350 home\n450 stop back";
    let run = Sim::new(&root.join("../../apps/hello"))
        .and_then(|sim| sim.behind("ticker"))
        .and_then(|sim| Ok(sim.run(&script(steps)?)));
    let run = run.map(|run| (run.written, run.error));
    let expected = fs::read_to_string(root.join("tests/hello-ticker.txt"));
    assert_eq!(run, Ok((expected.unwrap_or_default(), None)));
}
