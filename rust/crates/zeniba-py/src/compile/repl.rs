//! Whether a REPL reads another line before it compiles what it has.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/repl.c, MIT.
// Copyright (c) 2013, 2014 Damien P. George

/// The words that begin a statement with a body, which an empty line ends.
/// `async` is not one, as there is no `async`.
const COMPOUND: [&[u8]; 7] = [b"if", b"while", b"for", b"try", b"with", b"def", b"class"];

/// `mp_repl_continue_with_input`: `input` is what has been typed so far, with a
/// line end between its lines. `true` asks for one more line.
#[must_use]
pub fn continue_with_input(input: &[u8]) -> bool {
    let Some(&last) = input.last() else {
        return false;
    };
    let compound = input.starts_with(b"@")
        || COMPOUND.iter().any(|word| {
            input.strip_prefix(*word).is_some_and(|rest| {
                !rest
                    .first()
                    .is_some_and(|&c| c.is_ascii_alphanumeric() || c == b'_' || c >= 0x80)
            })
        });
    let (mut round, mut square, mut curly) = (0_i32, 0_i32, 0_i32);
    // The quote that is open, and whether there are three of them.
    let mut quote: Option<(u8, bool)> = None;
    let mut rest = input;
    while let [c, more @ ..] = rest {
        rest = more;
        match (*c, quote) {
            (b'\'' | b'"', _) => {
                let triple = more.starts_with(&[*c, *c]);
                match quote {
                    None => {
                        quote = Some((*c, triple));
                        if triple {
                            rest = more.get(2..).unwrap_or_default();
                        }
                    }
                    Some((open, true)) if open == *c && triple => {
                        quote = None;
                        rest = more.get(2..).unwrap_or_default();
                    }
                    Some((open, false)) if open == *c => quote = None,
                    Some(_) => {}
                }
            }
            (b'\\', Some(_)) if matches!(more.first(), Some(b'\'' | b'"' | b'\\')) => {
                rest = more.get(1..).unwrap_or_default();
            }
            (b'(', None) => round = round.saturating_add(1),
            (b')', None) => round = round.saturating_sub(1),
            (b'[', None) => square = square.saturating_add(1),
            (b']', None) => square = square.saturating_sub(1),
            (b'{', None) => curly = curly.saturating_add(1),
            (b'}', None) => curly = curly.saturating_sub(1),
            _ => {}
        }
    }
    // An open triple quote, an open bracket outside a string, a backslash at
    // the end, or a compound statement that no empty line has ended.
    matches!(quote, Some((_, true)))
        || (round > 0 || square > 0 || curly > 0) && quote.is_none()
        || last == b'\\'
        || compound && last != b'\n'
}

#[cfg(test)]
mod tests {
    use super::continue_with_input;

    #[test]
    fn what_asks_for_another_line() {
        let more: [&[u8]; 14] = [
            b"if x:",
            b"if x:\n    pass",
            b"@d",
            b"def f():",
            b"class(",
            b"f(",
            b"a = [1,",
            b"{1: (2,",
            b"'''abc",
            b"\"\"\"a\n''' b",
            b"x = 1 + \\",
            b"'(' + (",
            b"'\\'' + (",
            b"''' ' ''' + (",
        ];
        for input in more {
            assert!(continue_with_input(input), "{input:?}");
        }
        let done: [&[u8]; 12] = [
            b"",
            b"x",
            b"iffy = 1",
            b"if_ = 1",
            b"if x:\n    pass\n",
            b"f(1)",
            b")",
            b"'('",
            b"'abc",
            b"'''abc'''",
            b"\"(\" \")\"",
            b"'a(",
        ];
        for input in done {
            assert!(!continue_with_input(input), "{input:?}");
        }
    }
}
