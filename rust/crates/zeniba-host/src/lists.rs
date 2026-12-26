//! The lists of tests that do not pass, and what a run says about them.
//!
//! A line is a test, or a pattern with `*`, then white space and the reason.
//! `#` starts a comment line. A failing test must be on a list, and a listed
//! test must not pass, so a list cannot rot.

use std::fmt;

#[derive(Debug, PartialEq, Eq)]
pub struct Entry {
    pub pattern: String,
    pub reason: String,
}

#[derive(Debug, PartialEq, Eq)]
pub enum ListError {
    /// The line of an entry without a reason.
    NoReason(usize),
}

pub fn parse(text: &str) -> Result<Vec<Entry>, ListError> {
    let mut entries = Vec::new();
    for (at, line) in text.lines().enumerate() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let (pattern, reason) = line
            .split_once(char::is_whitespace)
            .ok_or(ListError::NoReason(at + 1))?;
        entries.push(Entry {
            pattern: pattern.to_owned(),
            reason: reason.trim_start().to_owned(),
        });
    }
    Ok(entries)
}

/// Whether `name` matches, where `*` stands for any text, also with `/`.
pub fn matches(pattern: &str, name: &str) -> bool {
    let Some((first, rest)) = pattern.split_once('*') else {
        return pattern == name;
    };
    let Some(mut name) = name.strip_prefix(first) else {
        return false;
    };
    let mut parts = rest.split('*').peekable();
    while let Some(part) = parts.next() {
        if parts.peek().is_none() {
            return name.ends_with(part);
        }
        // The leftmost match leaves the most for the parts that follow.
        match name.split_once(part) {
            Some((_, after)) => name = after,
            None => return false,
        }
    }
    false
}

#[derive(Debug, PartialEq, Eq)]
pub enum Finding {
    /// Fails and is on no list.
    Failed(String),
    /// Passes and is on a list.
    Passed { test: String, pattern: String },
    /// An entry without `*` for a folder that ran, which has no such test.
    Unknown(String),
}

impl fmt::Display for Finding {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Failed(test) => write!(f, "fails and is on no list: {test}"),
            Self::Passed { test, pattern } => {
                write!(f, "passes, take it off the list: {test} ({pattern})")
            }
            Self::Unknown(pattern) => write!(f, "listed, but there is no such test: {pattern}"),
        }
    }
}

/// `results` has one line for each test: name, tab, `pass`, `fail`, `skip` or
/// `ignored`. `groups` are the folders that ran in full.
pub fn check(results: &str, entries: &[Entry], groups: &[String]) -> Vec<Finding> {
    let mut findings = Vec::new();
    let mut names = Vec::new();
    for (name, status) in results.lines().filter_map(|line| line.split_once('\t')) {
        names.push(name);
        let listed = entries.iter().find(|e| matches(&e.pattern, name));
        match (status, listed) {
            ("fail", None) => findings.push(Finding::Failed(name.to_owned())),
            ("pass", Some(entry)) => findings.push(Finding::Passed {
                test: name.to_owned(),
                pattern: entry.pattern.clone(),
            }),
            _ => {}
        }
    }
    for entry in entries {
        let ran = entry
            .pattern
            .split_once('/')
            .is_some_and(|(folder, _)| groups.iter().any(|group| group == folder));
        if ran && !entry.pattern.contains('*') && !names.contains(&entry.pattern.as_str()) {
            findings.push(Finding::Unknown(entry.pattern.clone()));
        }
    }
    findings
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lines() {
        let entries = parse("# x\n\na/b.py  RS13: class\n").unwrap();
        assert_eq!(entries[0].pattern, "a/b.py");
        assert_eq!(entries[0].reason, "RS13: class");
        assert_eq!(parse("a/b.py\n"), Err(ListError::NoReason(1)));
    }

    #[test]
    fn patterns() {
        assert!(matches("import/*", "import/a/b.py"));
        assert!(matches("a/*_x*.py", "a/b_x_c.py"));
        assert!(!matches("a/*.py", "b/a.py"));
        assert!(!matches("a/b.py", "a/b.pyc"));
        assert!(!matches("*ab*ab", "ab"));
    }

    #[test]
    fn findings() {
        let entries = parse("g/a.py r\ng/gone.py r\nh/other.py r\ng/s.py r\n").unwrap();
        let results = "g/a.py\tpass\ng/b.py\tfail\ng/s.py\tskip\n";
        let found = check(results, &entries, &["g".to_owned()]);
        assert_eq!(
            found,
            [
                Finding::Passed {
                    test: "g/a.py".into(),
                    pattern: "g/a.py".into()
                },
                Finding::Failed("g/b.py".into()),
                Finding::Unknown("g/gone.py".into()),
            ]
        );
    }
}
