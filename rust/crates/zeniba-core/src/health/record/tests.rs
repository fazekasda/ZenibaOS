use core::fmt::Write;

use super::*;

fn sample() -> Record {
    let mut record = Record::new(Reason::Panic, 1);
    record.sequence = 7;
    record.exception = 3;
    record.pc = 0x1000_1234;
    record.lr = 0x1000_4321;
    record.cfsr = CFSR_STKOF;
    record.hfsr = 0x4000_0000;
    record.address = 0x2000_0000;
    record.line = 99;
    record.uptime_ms = 0x1_0000_0002;
    record.text.push("src/main.rs: planted");
    record
}

#[test]
fn a_record_survives_encoding() {
    let record = sample();
    assert_eq!(Record::decode(&record.encode()), Some(record));
}

#[test]
fn every_changed_bit_is_refused() {
    let good = sample().encode();
    for byte in 0..RECORD_BYTES {
        for bit in 0..8 {
            let mut bad = good;
            bad[byte] ^= 1 << bit;
            assert_eq!(Record::decode(&bad), None, "byte {byte} bit {bit}");
        }
    }
}

#[test]
fn memory_after_power_on_is_no_record() {
    for fill in [0, 0xff, 0xa5] {
        assert_eq!(Record::decode(&[fill; RECORD_BYTES]), None);
    }
}

#[test]
fn a_checked_record_with_unknown_reason_or_long_text_is_refused() {
    for (at, value) in [(AT_REASON, 0), (AT_REASON, 11), (AT_TEXT_LEN, 81)] {
        let mut bytes = sample().encode();
        bytes[at] = value;
        let sum = checksum(&bytes[..AT_CHECKSUM]);
        put(&mut bytes, AT_CHECKSUM, &sum.to_le_bytes());
        assert_eq!(Record::decode(&bytes), None);
    }
}

#[test]
fn text_is_cut_on_a_character_boundary() {
    let mut text = Text::new();
    text.push(core::str::from_utf8(&[b'a'; TEXT_BYTES - 1]).unwrap());
    assert_eq!(text.as_str().len(), TEXT_BYTES - 1);
    text.push("é");
    assert_eq!(text.as_str().len(), TEXT_BYTES - 1);
    write!(text, "bcd").unwrap();
    assert!(text.as_str().ends_with("ab"));
    assert_eq!(text.as_str().len(), TEXT_BYTES);
}

#[test]
fn a_long_path_keeps_its_end() {
    let mut text = Text::new();
    text.push_path("/home/é/.cargo/registry/src/some-long-crate-name-1.2.3/src/lib.rs");
    assert!(text.as_str().ends_with("/src/lib.rs"));
    assert!(text.as_str().len() <= PATH_BYTES);
}

#[test]
fn faults_are_named() {
    assert_eq!(Reason::of_fault(3, 0), Reason::HardFault);
    assert_eq!(Reason::of_fault(4, 0), Reason::MemoryFault);
    assert_eq!(Reason::of_fault(3, CFSR_STKOF), Reason::StackOverflow);
    assert_eq!(Reason::of_fault(40, 0), Reason::Unexpected);
}

#[test]
fn a_frame_is_read_only_if_it_was_stacked() {
    assert!(frame_stacked(0, 0x100, 0x100));
    assert!(frame_stacked(CFSR_STKOF, 0x120, 0x100));
    assert!(!frame_stacked(CFSR_STKOF, 0x100, 0x100));
    assert!(!frame_stacked(CFSR_MSTKERR, 0x200, 0x100));
    assert!(!frame_stacked(CFSR_STKERR, 0x200, 0x100));
}

#[test]
fn the_fault_address_needs_its_valid_bit() {
    assert_eq!(fault_address(0, 1, 2), 0);
    assert_eq!(fault_address(CFSR_MMARVALID, 1, 2), 1);
    assert_eq!(fault_address(CFSR_BFARVALID, 1, 2), 2);
}

#[test]
fn the_sequence_starts_at_one_and_counts() {
    let (first, stored) = next_sequence([0, 0]);
    assert_eq!(first, 1);
    assert_eq!(next_sequence(stored).0, 2);
    assert_eq!(next_sequence([u32::MAX, 0]).0, 0);
}
