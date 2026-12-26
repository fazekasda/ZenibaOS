extern crate std;

use std::string::String;
use std::vec::Vec;

use super::TokenKind::{self, *};
use super::{MAX_BRACKETS, MAX_INDENT, Token, new_lexer, next_token, text};
use crate::heap::Heap;
use crate::string::new_bytes;

const WORDS: usize = 1 << 14;

struct Seen {
    token: Token,
    /// The text of a name, number or string, else empty.
    text: String,
}

/// All tokens up to `End`, and how many calls used up their fuel.
fn lex_with(source: &[u8], fuel: u32) -> (Vec<Seen>, usize) {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let source = new_bytes(&mut heap, source).unwrap();
    let lexer = new_lexer(&mut heap, source).unwrap();
    let mut seen = Vec::new();
    let mut pauses = 0;
    loop {
        let mut left = fuel;
        let Some(token) = next_token(&mut heap, lexer, &mut left).unwrap() else {
            pauses += 1;
            continue;
        };
        let with_text = matches!(
            token.kind,
            Name | Integer | FloatOrImag | TokenKind::String | Bytes
        );
        let text = if with_text {
            String::from_utf8_lossy(text(&heap, &token).unwrap()).into_owned()
        } else {
            String::new()
        };
        seen.push(Seen { token, text });
        if token.kind == End {
            return (seen, pauses);
        }
    }
}

fn lex(source: &str) -> Vec<Seen> {
    lex_with(source.as_bytes(), 1000).0
}

fn check(source: &str, expected: &[(TokenKind, &str)]) {
    let seen = lex(source);
    let got: Vec<_> = seen
        .iter()
        .map(|s| (s.token.kind, s.text.as_str()))
        .collect();
    assert_eq!(got, expected, "{source:?}");
}

/// The first token alone.
fn first(source: &str) -> (TokenKind, String) {
    let seen = lex(source).swap_remove(0);
    (seen.token.kind, seen.text)
}

#[test]
fn lines_indentation_and_joining() {
    let n = (Newline, "");
    let e = (End, "");
    check("", &[e]);
    check(
        "a = 1",
        &[(Name, "a"), (DelEqual, ""), (Integer, "1"), n, e],
    );
    check(
        "if x:\r\n    pass\r\n",
        &[
            (KwIf, ""),
            (Name, "x"),
            (DelColon, ""),
            n,
            (Indent, ""),
            (KwPass, ""),
            n,
            (Dedent, ""),
            e,
        ],
    );
    check(
        "(1,\n # c\n2)",
        &[
            (DelParenOpen, ""),
            (Integer, "1"),
            (DelComma, ""),
            (Integer, "2"),
            (DelParenClose, ""),
            n,
            e,
        ],
    );
    check("a\\\nb", &[(Name, "a"), (Name, "b"), n, e]);
    check(
        "if x:\n    a\n  b",
        &[
            (KwIf, ""),
            (Name, "x"),
            (DelColon, ""),
            n,
            (Indent, ""),
            (Name, "a"),
            (DedentMismatch, ""),
            (Dedent, ""),
            (Name, "b"),
            n,
            e,
        ],
    );
    assert_eq!(first("  x").0, Indent);
}

#[test]
fn lines_and_columns() {
    let places: Vec<_> = lex("a\n\tb")
        .iter()
        .map(|s| (s.token.kind, s.token.line, s.token.column))
        .collect();
    assert_eq!(
        places,
        [
            (Name, 1, 1),
            (Newline, 1, 2),
            (Indent, 2, 9),
            (Name, 2, 9),
            (Newline, 2, 10),
            (Dedent, 3, 1),
            (End, 3, 1),
        ]
    );
}

#[test]
fn operators_and_keywords() {
    let kinds: Vec<_> = lex("**= // <<= <= < ... .. -> := != == @ async await __debug__ Nonea")
        .iter()
        .map(|s| s.token.kind)
        .collect();
    assert_eq!(
        kinds,
        [
            DelDblStarEqual,
            OpDblSlash,
            DelDblLessEqual,
            OpLessEqual,
            OpLess,
            Ellipsis,
            DelPeriod,
            DelPeriod,
            DelMinusMore,
            OpAssign,
            OpNotEqual,
            OpDblEqual,
            OpAt,
            KwAsync,
            KwAwait,
            KwTrue,
            Name,
            Newline,
            End,
        ]
    );
}

#[test]
fn numbers() {
    for (source, kind, expected) in [
        ("1_000", Integer, "1000"),
        ("0x_1F", Integer, "0x1F"),
        ("0b10", Integer, "0b10"),
        ("007", Integer, "007"),
        ("1.5e-3", FloatOrImag, "1.5e-3"),
        ("1E5", FloatOrImag, "1e5"),
        ("3j", FloatOrImag, "3j"),
        (".5", FloatOrImag, ".5"),
        ("1__2_", Integer, "12"),
        ("12ab", Integer, "12ab"),
    ] {
        assert_eq!(first(source), (kind, expected.into()), "{source}");
    }
}

#[test]
fn strings() {
    for (source, kind, expected) in [
        ("'abc'", TokenKind::String, "abc"),
        ("u'a' \"b\" '''c\nd'''", TokenKind::String, "abc\nd"),
        (
            r"'\x41\n\u00e9\101\q\''",
            TokenKind::String,
            "A\né\u{41}\\q'",
        ),
        (r"'a\U0001F600'", TokenKind::String, "a\u{1f600}"),
        ("'a\\\nb'", TokenKind::String, "ab"),
        (r"r'\n\''", TokenKind::String, r"\n\'"),
        (r"'\é'", TokenKind::String, "\\é"),
        (r"b'\x41\u1234'", Bytes, r"A\u1234"),
        ("rb'\\x' br'y'", Bytes, "\\xy"),
        ("\"\"", TokenKind::String, ""),
    ] {
        assert_eq!(first(source), (kind, expected.into()), "{source:?}");
    }
    check(
        "b'x' 'y'",
        &[
            (Bytes, "x"),
            (TokenKind::String, "y"),
            (Newline, ""),
            (End, ""),
        ],
    );
}

#[test]
fn errors() {
    for (source, kind) in [
        ("'abc", LonelyStringOpen),
        ("'''abc''", LonelyStringOpen),
        (r"'\x0'", LonelyStringOpen),
        (r"'\x0 '", Invalid),
        (r"'\U00110000'", Invalid),
        (r"'\N{DASH}'", UnicodeName),
        ("f'{}'", MalformedFString),
        ("f'{=}'", MalformedFString),
        ("$", Invalid),
        ("!", Invalid),
        ("\0", Invalid),
    ] {
        assert_eq!(first(source).0, kind, "{source:?}");
    }
}

#[test]
fn f_strings() {
    let call = [(DelPeriod, ""), (Name, "format"), (DelParenOpen, "")];
    let mut expected = std::vec![(TokenKind::String, "a {} b={:08x}{!r}{{")];
    expected.extend(call);
    for name in ["x", "b", "c"] {
        expected.extend([
            (DelParenOpen, ""),
            (Name, name),
            (DelParenClose, ""),
            (DelComma, ""),
        ]);
    }
    expected.extend([(DelParenClose, ""), (Newline, ""), (End, "")]);
    check("f'a {x} ' rf'{b=:08x}' f'{c!r}{{'", &expected);

    let mut nested = std::vec![(TokenKind::String, "{}")];
    nested.extend(call);
    nested.extend([(DelParenOpen, ""), (TokenKind::String, "{}")]);
    nested.extend(call);
    nested.extend([
        (DelParenOpen, ""),
        (Name, "x"),
        (DelParenClose, ""),
        (DelComma, ""),
        (DelParenClose, ""),
        (DelParenClose, ""),
        (DelComma, ""),
        (DelParenClose, ""),
        (Newline, ""),
        (End, ""),
    ]);
    check("f'{f\"{x}\"}'", &nested);
}

#[test]
fn lines_behind_an_f_string_are_counted_once() {
    let seen = lex("f'''{a +\nb}'''\nc");
    let c = seen.iter().find(|s| s.text == "c").unwrap();
    assert_eq!(c.token.line, 3);
}

#[test]
fn limits() {
    let mut source = String::new();
    for depth in 0..=MAX_INDENT + 1 {
        source.push_str(&" ".repeat(depth));
        source.push_str("if x:\n");
    }
    let deep = lex(&source);
    let at = deep.iter().find(|s| s.token.kind == IndentTooDeep).unwrap();
    assert_eq!(at.token.line as usize, MAX_INDENT + 1);

    let open = "(".repeat(MAX_BRACKETS as usize + 1);
    let kinds: Vec<_> = lex(&open).iter().map(|s| s.token.kind).collect();
    assert_eq!(kinds.get(MAX_BRACKETS as usize), Some(&BracketsTooDeep));
}

#[test]
fn long_strings_and_comments_take_many_steps() {
    let body = "ab\\n".repeat(200);
    let source = std::format!("#{}\n'{body}' x", "-".repeat(500));
    let (seen, pauses) = lex_with(source.as_bytes(), 1);
    assert!(pauses > 10);
    let string = seen.iter().find(|s| s.token.kind == TokenKind::String);
    assert_eq!(string.unwrap().text, "ab\n".repeat(200));
    assert!(seen.iter().any(|s| s.text == "x"));
}
