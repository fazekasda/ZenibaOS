extern crate std;

use std::vec::Vec;

use super::*;

fn write<'a>(items: &[Item<'a>], buffer: &mut [u8]) -> Result<usize, CodecError> {
    let mut writer = Writer::new(buffer);
    for item in items {
        writer.put(*item)?;
    }
    writer.finish()
}

fn read(bytes: &[u8]) -> Result<Vec<Item<'_>>, CodecError> {
    let mut reader = Reader::new(bytes);
    let mut items = Vec::new();
    while let Some(item) = reader.read()? {
        items.push(item);
    }
    Ok(items)
}

const EVERY_KIND: &[Item<'static>] = &[
    Item::Dict(3),
    Item::Key("scalars"),
    Item::List(6),
    Item::None,
    Item::Bool(false),
    Item::Bool(true),
    Item::Int(i64::MIN),
    Item::Int(i64::MAX),
    Item::Float(0.1),
    Item::End,
    Item::Key("data"),
    Item::List(4),
    Item::Str("\u{e9}t\u{e9}"),
    Item::Bytes(&[0, 255]),
    Item::Handle([7; HANDLE]),
    Item::List(0),
    Item::End,
    Item::End,
    Item::Key(""),
    Item::Dict(0),
    Item::End,
    Item::End,
];

#[test]
fn every_kind_comes_back() {
    let mut buffer = [0; 512];
    let length = write(EVERY_KIND, &mut buffer).unwrap();
    assert_eq!(read(&buffer[..length]).as_deref(), Ok(EVERY_KIND));
}

#[test]
fn the_bytes_are_those_of_v1() {
    let mut buffer = [0; 64];
    let items = [
        Item::Dict(1),
        Item::Key("t"),
        Item::List(2),
        Item::Int(-2),
        Item::Str("a"),
        Item::End,
        Item::End,
    ];
    let length = write(&items, &mut buffer).unwrap();
    assert_eq!(
        buffer[..length],
        [
            7, 1, 0, 1, 0, b't', 6, 2, 0, 3, 254, 255, 255, 255, 255, 255, 255, 255, 5, 1, 0, b'a'
        ]
    );
}

#[test]
fn the_bytes_of_single_values() {
    let handle = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
    let cases: [(Item<'_>, &[u8]); 6] = [
        (Item::None, &[0]),
        (Item::Bool(false), &[1]),
        (Item::Bool(true), &[2]),
        (Item::Float(1.5), &[4, 0, 0, 0, 0, 0, 0, 0xf8, 0x3f]),
        (Item::Bytes(&[0, 255]), &[8, 2, 0, 0, 255]),
        (
            Item::Handle(handle),
            &[9, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
        ),
    ];
    for (item, bytes) in cases {
        let mut buffer = [0; 16];
        let length = write(&[item], &mut buffer).unwrap();
        assert_eq!(&buffer[..length], bytes);
        assert_eq!(read(bytes), Ok(Vec::from([item])));
    }
}

/// The header is whole, and only the count says that too little follows.
#[test]
fn a_count_beyond_the_bytes_is_refused_at_once() {
    for bytes in [&[LIST, 2, 0, NONE][..], &[DICT, 2, 0, 0]] {
        assert_eq!(Reader::new(bytes).read(), Err(CodecError::Malformed));
    }
}

#[test]
fn a_reader_stays_failed() {
    for bytes in [&[10][..], &[INT], &[NONE, NONE]] {
        let mut reader = Reader::new(bytes);
        let mut result = reader.read();
        while let Ok(Some(_)) = result {
            result = reader.read();
        }
        assert_eq!(result, Err(CodecError::Malformed));
        assert_eq!(reader.read(), result);
    }
}

#[test]
fn floats_keep_their_bits() {
    let values = [
        f64::from(f32::MAX),
        f64::from(f32::MIN_POSITIVE),
        -0.0,
        f64::NAN,
        f64::MIN_POSITIVE / 2.0,
    ];
    for value in values {
        let mut buffer = [0; 9];
        let length = write(&[Item::Float(value)], &mut buffer).unwrap();
        let Ok(Some(Item::Float(back))) = Reader::new(&buffer[..length]).read() else {
            panic!("not a float");
        };
        assert_eq!(back.to_bits(), value.to_bits());
    }
}

#[test]
fn nesting_up_to_the_limit() {
    let mut buffer = [0; 64];
    let mut writer = Writer::new(&mut buffer);
    for _ in 0..DEPTH {
        writer.put(Item::List(1)).unwrap();
    }
    assert_eq!(writer.put(Item::List(0)), Err(CodecError::TooDeep));
    writer.put(Item::None).unwrap();
    for _ in 0..DEPTH {
        writer.put(Item::End).unwrap();
    }
    let length = writer.finish().unwrap();
    assert!(read(&buffer[..length]).is_ok());

    let mut deeper = [LIST, 1, 0].repeat(DEPTH + 1);
    deeper.push(NONE);
    assert_eq!(read(&deeper), Err(CodecError::TooDeep));
}

#[test]
fn the_buffer_is_the_limit() {
    let text = "x".repeat(509);
    let mut buffer = [0; 512];
    assert_eq!(write(&[Item::Str(&text)], &mut buffer), Ok(512));
    assert_eq!(
        write(&[Item::Str(&text)], &mut buffer[..511]),
        Err(CodecError::TooLong)
    );
    let long = "x".repeat(65_536);
    let mut large = std::vec![0; 70_000];
    assert_eq!(
        write(&[Item::Str(&long)], &mut large),
        Err(CodecError::TooLong)
    );
}

#[test]
fn items_that_form_no_value() {
    let mut buffer = [0; 64];
    for items in [
        &[][..],
        &[Item::End],
        &[Item::Key("k")],
        &[Item::None, Item::None],
        &[Item::List(1)],
        &[Item::List(1), Item::End],
        &[Item::List(0), Item::None],
        &[Item::Dict(1), Item::None],
        &[Item::Dict(1), Item::Key("k"), Item::Key("k")],
        &[Item::Dict(1), Item::Key("k"), Item::End],
    ] {
        assert_eq!(write(items, &mut buffer), Err(CodecError::Malformed));
    }
}

#[test]
fn broken_input() {
    let mut buffer = [0; 512];
    let length = write(EVERY_KIND, &mut buffer).unwrap();
    for end in 0..length {
        assert_eq!(read(&buffer[..end]), Err(CodecError::Malformed), "{end}");
    }
    buffer[length] = NONE;
    assert_eq!(read(&buffer[..=length]), Err(CodecError::Malformed));
    for bytes in [
        &[10][..],
        &[STR, 1, 0, 0xff],
        &[LIST, 255, 255, NONE],
        &[DICT, 1, 0, 1, 0, 0xff, NONE],
    ] {
        assert_eq!(read(bytes), Err(CodecError::Malformed));
    }
}

#[test]
fn random_bytes_end() {
    let mut state = 0x9e37_79b9_7f4a_7c15_u64;
    let mut bytes = [0; 64];
    for _ in 0..100_000 {
        for byte in &mut bytes {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            // Mostly small values, which are tags and short lengths.
            *byte = (state % 12) as u8;
        }
        let mut reader = Reader::new(&bytes);
        let mut items = 0;
        while let Ok(Some(_)) = reader.read() {
            items += 1;
            assert!(items <= 2 * bytes.len());
        }
    }
}
