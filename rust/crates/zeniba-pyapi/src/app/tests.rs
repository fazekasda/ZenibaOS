extern crate std;

use std::format;
use std::string::String;

use super::*;

fn parse(text: &str) -> Result<Manifest, Refused> {
    Manifest::parse(text.as_bytes())
}

#[test]
fn reads_the_known_keys_and_skips_others() {
    assert_eq!(parse("{}"), Ok(Manifest::default()));
    let manifest = parse(
        "\u{FEFF} {\"name\": \"My \\u0063lock\", \"memory\": 512,\n\t\"x\": [1, -0.5e+3, \
         true, false, null, \"}\", {\"name\": 1}, []], \"background\": \"w.mpy\",\r\n\
         \"needs\": [\"ip\", \"monitor\"]} ",
    )
    .unwrap();
    assert_eq!(manifest.name.unwrap().as_str(), "My clock");
    assert_eq!(manifest.memory_kb, Some(512));
    assert_eq!(manifest.background.unwrap().as_str(), "w.mpy");
    let needs = Needs {
        ip: true,
        monitor: true,
        ethernet: false,
    };
    assert_eq!(manifest.needs, needs);
    // A key that is too long to be a known one.
    let long = "k".repeat(200);
    assert_eq!(parse(&format!("{{\"{long}\": \"{long}\"}}")), parse("{}"));
    // The last of two counts.
    let twice = parse("{\"memory\": 16, \"memory\": 8192}").unwrap();
    assert_eq!(twice.memory_kb, Some(8192));
    let pair = parse("{\"name\": \"\\ud83d\\ude00\"}").unwrap();
    assert_eq!(pair.name.unwrap().as_str(), "\u{1F600}");
}

#[test]
fn refuses_wrong_values() {
    let long = "n".repeat(33);
    for (text, why) in [
        (format!("{{\"name\": \"{long}\"}}"), Refused::Name),
        ("{\"name\": \"\"}".into(), Refused::Name),
        ("{\"name\": \"a\\nb\"}".into(), Refused::Name),
        ("{\"name\": 1}".into(), Refused::Name),
        ("{\"name\": null}".into(), Refused::Name),
        ("{\"memory\": 0}".into(), Refused::Memory),
        ("{\"memory\": true}".into(), Refused::Memory),
        ("{\"name\": true}".into(), Refused::Name),
        ("{\"name\": \"a\\udead\"}".into(), Refused::Name),
        ("{\"name\": \"\\ud800\"}".into(), Refused::Name),
        ("{\"name\": \"\\ud800\\u0041\"}".into(), Refused::Name),
        ("{\"name\": \"a\u{61C}\"}".into(), Refused::Name),
        ("{\"name\": \"\\u200b\"}".into(), Refused::Name),
        ("{\"name\": \"a\\u200d\"}".into(), Refused::Name),
        ("{\"name\": \"\\u2060\"}".into(), Refused::Name),
        ("{\"name\": \"\\ufeff\"}".into(), Refused::Name),
        (
            "{\"background\": \"caf\u{e9}.py\"}".into(),
            Refused::Background,
        ),
        ("{\"background\": \"a-b.py\"}".into(), Refused::Background),
        ("{\"background\": \"w.PY\"}".into(), Refused::Background),
        ("{\"name\": \"   \"}".into(), Refused::Name),
        ("{\"name\": \"a\u{202E}b\"}".into(), Refused::Name),
        ("{\"name\": \"\\u200f\"}".into(), Refused::Name),
        ("{\"name\": \"a\u{2066}\"}".into(), Refused::Name),
        (
            "{\"background\": \"main.py\"}".into(),
            Refused::BackgroundIsMain,
        ),
        (
            "{\"background\": \"Main.MPY\"}".into(),
            Refused::BackgroundIsMain,
        ),
        ("{\"memory\": 15}".into(), Refused::Memory),
        ("{\"memory\": 8193}".into(), Refused::Memory),
        ("{\"memory\": 99999999999999}".into(), Refused::Memory),
        ("{\"memory\": -64}".into(), Refused::Memory),
        ("{\"memory\": 64.5}".into(), Refused::Memory),
        ("{\"memory\": 1e3}".into(), Refused::Memory),
        ("{\"memory\": 2048.0}".into(), Refused::Memory),
        ("{\"memory\": \"64\"}".into(), Refused::Memory),
        ("{\"background\": \"../w.py\"}".into(), Refused::Background),
        ("{\"background\": \"lib/w.py\"}".into(), Refused::Background),
        ("{\"background\": \"w.txt\"}".into(), Refused::Background),
        ("{\"background\": \".py\"}".into(), Refused::Background),
        ("{\"background\": \"1.py\"}".into(), Refused::Background),
        ("{\"needs\": \"ip\"}".into(), Refused::Needs),
        ("{\"needs\": [\"usb\"]}".into(), Refused::Needs),
        ("{\"needs\": [1]}".into(), Refused::Needs),
    ] {
        assert_eq!(parse(&text), Err(why), "{text}");
    }
}

#[test]
fn refuses_what_is_not_json() {
    for text in ["[]", "1", "\"x\"", " null ", "[{\"a\": 1}]"] {
        assert_eq!(parse(text), Err(Refused::ManifestNotObject), "{text}");
    }
    for text in [
        "",
        "[",
        "[1,]",
        "1 2",
        "{",
        "{\"needs\": [\"ip\",]}",
        "{\"needs\": [,]}",
        "{\"name\": }",
        "{\"memory\": ,}",
        "{}{}",
        "{} x",
        "{\"a\"}",
        "{\"a\":}",
        "{\"a\": 1,}",
        "{,}",
        "{a: 1}",
        "{\"a\": 01}",
        "{\"a\": 1.}",
        "{\"a\": -}",
        "{\"a\": +1}",
        "{\"a\": tru}",
        "{\"a\": [1,]}",
        "{\"a\": [1}",
        "{\"a\": {1: 2}}",
        "{\"a\": \"\u{1}\"}",
        "{\"a\": \"\\x\"}",
        "{\"name\":tru}",
        "{\"name\": 1 2}",
        "{\"memory\":64e}",
        "{\"memory\":064}",
        "{\"memory\":0512}",
        "{\"memory\": 15x}",
        "{\"memory\": -}",
        "{\"needs\": [\"ip\" \"ip\"]}",
        "{\"background\": nul}",
        "{\"a\": \"\\ud800\\u12\"}",
        "{\"a\": \"\\u12g4\"}",
        "{\"a\": \"",
    ] {
        assert!(
            matches!(parse(text), Err(Refused::ManifestSyntax { .. })),
            "{text}"
        );
    }
}

#[test]
fn skips_half_a_pair_under_an_unknown_key() {
    for text in [
        "{\"extra\": \"\\uDEAD\"}",
        "{\"extra\": \"\\ud800x\\ud800\\u0041\"}",
        "{\"\\udc00\": 1}",
    ] {
        assert_eq!(parse(text), Ok(Manifest::default()), "{text}");
    }
}

#[test]
fn tells_broken_json_before_a_wrong_value() {
    for (text, line) in [
        ("{\"name\":1,\n}", 2),
        ("{\"background\":false} garbage", 1),
        ("{\"name\": 1,\n\"memory\": 2,\n", 3),
        ("{\"memory\": 1,\n\"name\": \"a", 2),
    ] {
        assert_eq!(parse(text), Err(Refused::ManifestSyntax { line }), "{text}");
    }
    // Of wrong values in a good file the first counts.
    let both = parse("{\"memory\": 1, \"name\": 2}");
    assert_eq!(both, Err(Refused::Memory));
}

#[test]
fn says_the_line_of_a_mistake() {
    for (bytes, line) in [
        (&b""[..], 1),
        (b"{\"a\": 1,}", 1),
        (b"{\n  \"a\": 1,\n}", 3),
        (b"{\n  \"name\": \"no end,\n  \"a\": 1\n}", 2),
        (b"{\n\n \"a\": \"\xFF\"}", 3),
        (b"[\n1,\n]", 3),
        (b"{\r\"x\":1,\r}", 3),
        (b"{\r\n\"x\":1,\r\n}", 3),
        (b"{\n\"x\": \"\\\n\"}", 2),
        (b"{\n\"x\": \"\\u12\n\"}", 2),
        (b"{\r\"x\": \"\\\r\n\"}", 2),
    ] {
        let refused = Manifest::parse(bytes).unwrap_err();
        assert_eq!(refused, Refused::ManifestSyntax { line }, "{bytes:?}");
        let text = format!("app.json is not valid JSON, line {line}");
        assert_eq!(format!("{refused}"), text);
    }
}

#[test]
fn takes_values_up_to_their_limits() {
    for (memory, kb) in [("16", 16), ("8192", 8192)] {
        let manifest = parse(&format!("{{\"memory\": {memory}}}")).unwrap();
        assert_eq!(manifest.memory_kb, Some(kb));
    }
    for (len, good) in [(32, true), (33, false)] {
        let name = "n".repeat(len);
        let found = parse(&format!("{{\"name\": \"{name}\"}}"));
        assert_eq!(found.is_ok(), good, "{len}: {found:?}");
        let file = format!("{}.py", "f".repeat(len - 3));
        let found = parse(&format!("{{\"background\": \"{file}\"}}"));
        assert_eq!(found.is_ok(), good, "{len}: {found:?}");
    }
}

#[test]
fn has_limits_of_size_and_depth() {
    let nested = |n: usize| format!("{{\"a\": {}{}}}", "[".repeat(n), "]".repeat(n));
    // The outer object is one of the 8.
    assert!(parse(&nested(7)).is_ok());
    assert_eq!(parse(&nested(8)), Err(Refused::ManifestDepth));
    assert_eq!(parse(&nested(400)), Err(Refused::ManifestDepth));
    let padded = |n: usize| format!("{{{}}}", " ".repeat(n - 2));
    assert!(parse(&padded(MANIFEST_MAX)).is_ok());
    assert_eq!(parse(&padded(MANIFEST_MAX + 1)), Err(Refused::ManifestSize));
}

#[test]
fn any_bytes_end_in_an_answer() {
    let mut state = 0x9E37_79B9_u32;
    let mut random = move |n: u32| {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        state % n
    };
    const PIECES: &[u8] = b"{}[]\":,\\ un0123e.-+tfaname\xff\x01";
    for _ in 0..20_000 {
        let len = random(64);
        let mut bytes: std::vec::Vec<u8> = (0..len)
            .map(|_| PIECES[random(PIECES.len() as u32) as usize])
            .collect();
        if random(2) == 0 {
            bytes.insert(0, b'{');
        }
        let _ = Manifest::parse(&bytes);
    }
}

#[test]
fn names_folders_and_numbers_them() {
    let good = ["a", "Clock", "my-app_2.0", &"f".repeat(FOLDER_MAX)];
    for name in good {
        assert!(is_folder_name(name), "{name}");
    }
    let long = "f".repeat(FOLDER_MAX + 1);
    for name in [
        "",
        ".",
        "..",
        ".git",
        "a.",
        "a ",
        "a/b",
        "a\\b",
        "caf\u{e9}",
        &long,
    ] {
        assert!(!is_folder_name(name), "{name}");
    }

    let mut apps = Apps::new();
    let clock = apps.number("Clock").unwrap();
    assert_eq!(clock, App(1));
    assert_eq!(apps.number("CLOCK"), Ok(clock));
    assert_eq!(apps.folder(clock), Some("Clock"));
    assert_eq!(apps.folder(App(0)), None);
    assert_eq!(apps.folder(App(2)), None);
    assert_eq!(apps.folder(App(u32::MAX)), None);
    assert_eq!(apps.number("a/b"), Err(Refused::FolderName));
    for n in 1..APPS {
        let name: String = format!("app{n}");
        assert_eq!(apps.number(&name), Ok(App(n as u32 + 1)));
    }
    assert_eq!(apps.number("one-more"), Err(Refused::TooManyApps));
    assert_eq!(apps.number("clock"), Ok(clock));
}
