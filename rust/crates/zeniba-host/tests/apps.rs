//! Runs each app of `tests/apps` as the badge would and compares what it
//! writes with `expected.txt`. `script.txt` says what happens to it.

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
        let written = run.unwrap_or_else(|error| error);
        if written != read("expected.txt") {
            failed.push(format!("== {}\n{written}", folder.display()));
        }
    }
    assert!(failed.is_empty(), "{}", failed.join(""));
}
