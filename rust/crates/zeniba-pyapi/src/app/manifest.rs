//! `app.json`. It is read before an app has an arena, so the parser has a
//! fixed size and no recursion. Unknown keys are skipped.

use super::{ENTRIES, FILE_MAX, NAME_MAX, Refused, Text};

/// The line is put in when the error leaves the parser.
const SYNTAX: Refused = Refused::ManifestSyntax { line: 0 };

/// Bytes of `app.json`.
pub const MANIFEST_MAX: usize = 1024;
/// Objects and lists inside each other, the outer object included.
const DEPTH: usize = 8;
/// The longest string that is kept: a name or a file.
const STRING: usize = if NAME_MAX > FILE_MAX {
    NAME_MAX
} else {
    FILE_MAX
};

/// The low network levels that an app asks for.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Needs {
    pub ethernet: bool,
    pub ip: bool,
    pub monitor: bool,
}

/// What `app.json` says. `None` leaves the choice to the system.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Manifest {
    pub name: Option<Text<NAME_MAX>>,
    pub memory_kb: Option<u32>,
    /// The file of a second program for a background slot.
    pub background: Option<Text<FILE_MAX>>,
    pub needs: Needs,
}

impl Manifest {
    pub fn parse(bytes: &[u8]) -> Result<Self, Refused> {
        if bytes.len() > MANIFEST_MAX {
            return Err(Refused::ManifestSize);
        }
        // Windows Notepad writes a byte order mark.
        let bytes = bytes.strip_prefix(b"\xEF\xBB\xBF").unwrap_or(bytes);
        let mut json = Json { bytes, at: 0 };
        let manifest = match core::str::from_utf8(bytes) {
            Ok(_) => Self::read(&mut json),
            Err(error) => {
                json.at = error.valid_up_to();
                Err(SYNTAX)
            }
        };
        manifest.map_err(|refused| match refused {
            Refused::ManifestSyntax { .. } => Refused::ManifestSyntax { line: json.line() },
            other => other,
        })
    }

    fn read(json: &mut Json<'_>) -> Result<Self, Refused> {
        let mut manifest = Self::default();
        if !json.eat(b'{') {
            // Another value, or no JSON at all.
            json.skip(DEPTH)?;
            return json.end().and(Err(Refused::ManifestNotObject));
        }
        let mut first = true;
        while !json.end_of(b'}', &mut first)? {
            let key = json.string()?;
            json.expect(b':')?;
            json.value_there()?;
            match key.as_ref().map(Text::as_str) {
                Some("name") => manifest.name = Some(json.name()?),
                Some("memory") => manifest.memory_kb = Some(json.memory()?),
                Some("background") => manifest.background = Some(json.file()?),
                Some("needs") => manifest.needs = json.needs()?,
                _ => json.skip(DEPTH - 1)?,
            }
        }
        json.end().map(|()| manifest)
    }
}

struct Json<'a> {
    bytes: &'a [u8],
    at: usize,
}

impl Json<'_> {
    /// The next byte that is not space.
    fn peek(&mut self) -> Option<u8> {
        loop {
            match self.bytes.get(self.at) {
                Some(b' ' | b'\t' | b'\r' | b'\n') => self.at += 1,
                other => return other.copied(),
            }
        }
    }

    /// The line of the next byte, from 1.
    fn line(&self) -> u32 {
        let before = self.bytes.get(..self.at).unwrap_or(self.bytes);
        before.iter().filter(|&&b| b == b'\n').count() as u32 + 1
    }

    fn end(&mut self) -> Result<(), Refused> {
        match self.peek() {
            None => Ok(()),
            Some(_) => Err(SYNTAX),
        }
    }

    /// A missing value is a fault of the JSON and not of the key.
    fn value_there(&mut self) -> Result<(), Refused> {
        match self.peek() {
            Some(b'{' | b'[' | b'"' | b't' | b'f' | b'n' | b'-' | b'0'..=b'9') => Ok(()),
            _ => Err(SYNTAX),
        }
    }

    fn take(&mut self) -> Option<u8> {
        let byte = self.bytes.get(self.at).copied()?;
        self.at += 1;
        Some(byte)
    }

    fn eat(&mut self, byte: u8) -> bool {
        let there = self.peek() == Some(byte);
        if there {
            self.at += 1;
        }
        there
    }

    fn expect(&mut self, byte: u8) -> Result<(), Refused> {
        match self.eat(byte) {
            true => Ok(()),
            false => Err(SYNTAX),
        }
    }

    /// Before each entry of an object or a list: whether `close` ends it, and
    /// else the comma between two entries.
    fn end_of(&mut self, close: u8, first: &mut bool) -> Result<bool, Refused> {
        if self.eat(close) {
            return Ok(true);
        }
        if !core::mem::replace(first, false) {
            self.expect(b',')?;
        }
        Ok(false)
    }

    /// A string, `None` if it is longer than any that is kept.
    fn string(&mut self) -> Result<Option<Text<STRING>>, Refused> {
        self.expect(b'"')?;
        let mut text = Text::<STRING>::EMPTY;
        let mut fits = true;
        let mut push = |bytes: &[u8]| {
            let end = text.len + bytes.len();
            match text.bytes.get_mut(text.len..end) {
                Some(to) if fits => {
                    to.copy_from_slice(bytes);
                    text.len = end;
                }
                _ => fits = false,
            }
        };
        loop {
            match self.take() {
                Some(b'"') => break,
                Some(b'\\') => {
                    let c = match self.take() {
                        Some(b @ (b'"' | b'\\' | b'/')) => char::from(b),
                        Some(b'b') => '\u{8}',
                        Some(b'f') => '\u{c}',
                        Some(b'n') => '\n',
                        Some(b'r') => '\r',
                        Some(b't') => '\t',
                        Some(b'u') => self.unicode()?,
                        _ => return Err(SYNTAX),
                    };
                    push(c.encode_utf8(&mut [0; 4]).as_bytes());
                }
                Some(byte) if byte >= 0x20 => push(&[byte]),
                Some(_) => {
                    // A line end says that the quote is missing on its line.
                    self.at -= 1;
                    return Err(SYNTAX);
                }
                None => return Err(SYNTAX),
            }
        }
        Ok(fits.then_some(text))
    }

    /// What follows `\u`, with the second half of a pair.
    fn unicode(&mut self) -> Result<char, Refused> {
        let mut code = self.hex()?;
        if (0xD800..0xDC00).contains(&code) {
            if self.take() != Some(b'\\') || self.take() != Some(b'u') {
                return Err(SYNTAX);
            }
            let low = self.hex()?;
            if !(0xDC00..0xE000).contains(&low) {
                return Err(SYNTAX);
            }
            code = 0x1_0000 + ((code - 0xD800) << 10) + (low - 0xDC00);
        }
        char::from_u32(code).ok_or(SYNTAX)
    }

    fn hex(&mut self) -> Result<u32, Refused> {
        let mut code = 0;
        for _ in 0..4 {
            let digit = self.take().and_then(|b| char::from(b).to_digit(16));
            code = code * 16 + digit.ok_or(SYNTAX)?;
        }
        Ok(code)
    }

    /// The text of a string value of a known key.
    fn text(&mut self, wrong: Refused) -> Result<Text<STRING>, Refused> {
        match self.peek() {
            Some(b'"') => self.string()?.ok_or(wrong),
            _ => Err(wrong),
        }
    }

    fn name(&mut self) -> Result<Text<NAME_MAX>, Refused> {
        let text = self.text(Refused::Name)?;
        let text = text.as_str();
        // Marks and overrides of the direction would change the text around.
        let turns = |c| matches!(c, '\u{200E}' | '\u{200F}' | '\u{202A}'..='\u{202E}' | '\u{2066}'..='\u{2069}');
        if text.trim().is_empty() || text.chars().any(|c| c.is_control() || turns(c)) {
            return Err(Refused::Name);
        }
        Text::new(text).ok_or(Refused::Name)
    }

    /// A name in the folder, which is a Python name and `.py` or `.mpy`.
    fn file(&mut self) -> Result<Text<FILE_MAX>, Refused> {
        let text = self.text(Refused::Background)?;
        let text = text.as_str();
        if ENTRIES.iter().any(|entry| text.eq_ignore_ascii_case(entry)) {
            return Err(Refused::BackgroundIsMain);
        }
        let stem = text
            .strip_suffix(".py")
            .or_else(|| text.strip_suffix(".mpy"))
            .unwrap_or_default();
        let named = stem.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
            && stem.bytes().next().is_some_and(|b| !b.is_ascii_digit());
        match named {
            true => Text::new(text).ok_or(Refused::Background),
            false => Err(Refused::Background),
        }
    }

    /// Digits only: no sign, fraction or exponent.
    fn memory(&mut self) -> Result<u32, Refused> {
        self.peek();
        let from = self.at;
        let mut value = 0_u32;
        let mut digits = 0;
        while let Some(&byte @ b'0'..=b'9') = self.bytes.get(self.at) {
            value = value
                .saturating_mul(10)
                .saturating_add(u32::from(byte - b'0'));
            digits += 1;
            self.at += 1;
        }
        let whole = !matches!(self.bytes.get(self.at), Some(b'.' | b'e' | b'E'));
        // JSON has no number that starts with a zero.
        let zero = self.bytes.get(from) == Some(&b'0');
        match digits > 0 && whole && !zero && (16..=8192).contains(&value) {
            true => Ok(value),
            false => Err(Refused::Memory),
        }
    }

    fn needs(&mut self) -> Result<Needs, Refused> {
        if !self.eat(b'[') {
            return Err(Refused::Needs);
        }
        let mut needs = Needs::default();
        let mut first = true;
        while !self.end_of(b']', &mut first)? {
            self.value_there()?;
            match self.text(Refused::Needs)?.as_str() {
                "ethernet" => needs.ethernet = true,
                "ip" => needs.ip = true,
                "monitor" => needs.monitor = true,
                _ => return Err(Refused::Needs),
            }
        }
        Ok(needs)
    }

    /// Passes over one value of any kind, with `depth` objects and lists
    /// inside each other at most.
    fn skip(&mut self, depth: usize) -> Result<(), Refused> {
        // For each open one, whether it is an object and has no entry yet.
        let mut open = [(false, false); DEPTH];
        let mut len = 0;
        loop {
            match self.peek() {
                Some(b @ (b'{' | b'[')) => {
                    self.at += 1;
                    let free = open.get_mut(..depth).and_then(|open| open.get_mut(len));
                    *free.ok_or(Refused::ManifestDepth)? = (b == b'{', true);
                    len += 1;
                }
                Some(b'"') => {
                    self.string()?;
                }
                Some(b't') => self.word(b"true")?,
                Some(b'f') => self.word(b"false")?,
                Some(b'n') => self.word(b"null")?,
                _ => self.number()?,
            }
            // Closes what ends here and goes to the next value.
            loop {
                let Some((object, first)) = len.checked_sub(1).and_then(|n| open.get_mut(n)) else {
                    return Ok(());
                };
                let object = *object;
                let close = if object { b'}' } else { b']' };
                if self.end_of(close, first)? {
                    len -= 1;
                    continue;
                }
                if object {
                    self.string()?;
                    self.expect(b':')?;
                }
                break;
            }
        }
    }

    fn word(&mut self, word: &[u8]) -> Result<(), Refused> {
        let rest = self.bytes.get(self.at..).unwrap_or_default();
        match rest.starts_with(word) {
            true => {
                self.at += word.len();
                Ok(())
            }
            false => Err(SYNTAX),
        }
    }

    fn digits(&mut self) -> usize {
        let from = self.at;
        while matches!(self.bytes.get(self.at), Some(b'0'..=b'9')) {
            self.at += 1;
        }
        self.at - from
    }

    fn number(&mut self) -> Result<(), Refused> {
        self.eat(b'-');
        let zero = self.bytes.get(self.at) == Some(&b'0');
        let whole = self.digits();
        let mut good = whole == 1 || whole > 1 && !zero;
        if self.bytes.get(self.at) == Some(&b'.') {
            self.at += 1;
            good &= self.digits() > 0;
        }
        if matches!(self.bytes.get(self.at), Some(b'e' | b'E')) {
            self.at += 1;
            if matches!(self.bytes.get(self.at), Some(b'+' | b'-')) {
                self.at += 1;
            }
            good &= self.digits() > 0;
        }
        match good {
            true => Ok(()),
            false => Err(SYNTAX),
        }
    }
}
