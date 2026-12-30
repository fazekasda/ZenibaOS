//! `suite-check RESULTS CRASH_LOG LIST... -- GROUP...` for `rust/suite`.

#![forbid(unsafe_code)]

use std::fs;
use std::process::ExitCode;

use zeniba_host::lists;

fn main() -> ExitCode {
    match run() {
        Ok(true) => ExitCode::SUCCESS,
        Ok(false) => ExitCode::FAILURE,
        Err(message) => {
            eprintln!("suite-check: {message}");
            ExitCode::from(2)
        }
    }
}

fn read(path: &str) -> Result<String, String> {
    fs::read_to_string(path).map_err(|e| format!("{path}: {e}"))
}

fn run() -> Result<bool, String> {
    let mut args = std::env::args().skip(1);
    let usage = "usage: suite-check RESULTS CRASH_LOG LIST... -- GROUP...";
    let results = read(&args.next().ok_or(usage)?)?;
    let crashes = read(&args.next().ok_or(usage)?)?;
    let mut entries = Vec::new();
    for path in args.by_ref().take_while(|arg| arg != "--") {
        let list = lists::parse(&read(&path)?).map_err(|e| format!("{path}: {e:?}"))?;
        entries.extend(list);
    }
    let groups: Vec<String> = args.collect();
    let findings = lists::check(&results, &entries, &groups);
    for finding in &findings {
        println!("{finding}");
    }
    // A crash, a death by signal or a timeout is never an expected failure, also
    // in a listed test.
    for crash in crashes.lines() {
        println!("crash: {crash}");
    }
    println!(
        "suite: {} findings, {} crashes",
        findings.len(),
        crashes.lines().count()
    );
    Ok(findings.is_empty() && crashes.is_empty())
}
