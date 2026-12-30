//! The expected results come from `i128`, whose division rounds, bit
//! operations, shifts and casts to and from `f32` are those that Python needs.

extern crate std;

use std::format;
use std::string::String;

use std::vec::Vec;

use super::*;
use crate::heap::Progress;
use crate::string::{bytes_of, new_bytes, new_str, str_bytes};

const WORDS: usize = 1 << 16;

/// The integer of a magnitude of any length.
fn big(heap: &mut Heap<'_>, neg: bool, digits: &[u32]) -> Value {
    let block = alloc(heap, digits.len()).unwrap();
    write(heap, block, 0, digits).unwrap();
    finish(heap, block, digits.len(), neg).unwrap()
}

fn int(heap: &mut Heap<'_>, n: i128) -> Value {
    let m = n.unsigned_abs();
    let digits = [
        m as u32,
        (m >> 32) as u32,
        (m >> 64) as u32,
        (m >> 96) as u32,
    ];
    big(heap, n < 0, &digits)
}

/// The number of a value, which also has to have its one form.
fn model(heap: &Heap<'_>, value: Value) -> i128 {
    let n = Num::of(heap, value).unwrap();
    assert!(n.len <= 4);
    if value.is_reference() {
        let digits = heap.payload(value).unwrap();
        assert_ne!(digits.last(), Some(&0));
        assert!(digits.len() > 1 || small(digits[0], n.neg).is_none());
    }
    let mut digits = [0; 4];
    n.read(heap, 0, &mut digits).unwrap();
    let m = digits
        .iter()
        .rev()
        .fold(0_u128, |m, &d| (m << 32) | u128::from(d));
    if n.neg {
        0_i128.checked_sub_unsigned(m).unwrap()
    } else {
        i128::try_from(m).unwrap()
    }
}

/// Numbers on both sides of the small integers and of the digits.
fn samples() -> Vec<i128> {
    let mut list = std::vec![0, 1, 2, 3, 7, 10];
    for bits in [15, 30, 31, 32, 33, 62] {
        for n in [(1_i128 << bits) - 1, 1 << bits, (1 << bits) + 1] {
            list.push(n);
        }
    }
    list.extend([
        0x7fff_ffff_ffff_ffff,
        0x1234_5678_9abc_def0,
        0xffff_ffff_0000_0001,
    ]);
    let negative: Vec<i128> = list.iter().skip(1).map(|n| -n).collect();
    list.extend(negative);
    list
}

/// Pairs that make the guess of a quotient digit too large, so that it has to
/// be lowered, or the divisor added back (test cases of Hacker's Delight,
/// `divmnu`).
const HARD_DIVISIONS: [(i128, i128); 4] = [
    (
        0x8000_0000_0000_0000_0000_0003,
        0x2000_0000_0000_0000_0000_0001,
    ),
    (0x8000_0000_ffff_fffe_0000_0000, 0x8000_0000_ffff_ffff),
    (0x7fff_ffff_8000_0000_0000_0000, 0x8000_0000_0000_0001),
    (0x8000_0000_0000_0000_0000_0000, 0x8000_0000_0000_0001),
];

fn collect(heap: &mut Heap<'_>, roots: &[Value]) {
    heap.gc_start().unwrap();
    for &root in roots {
        heap.mark_root(root).unwrap();
    }
    while heap.gc_step(64, |_| {}).unwrap() != Progress::Done {}
}

/// Runs a job as a frame would: its state goes through the slots after every
/// step, and a collection runs between two steps.
fn run(heap: &mut Heap<'_>, start: Start, budget: usize, keep: &[Value]) -> Output {
    let mut job = match start {
        Start::Done(output) => return output,
        Start::Job(job) => job,
    };
    loop {
        let done = job.step(heap, &mut Budget::new(budget)).unwrap();
        let slots = job.save().unwrap();
        if let Some(output) = done {
            assert_eq!(job.step(heap, &mut Budget::new(budget)), Ok(Some(output)));
            return output;
        }
        let mut roots = slots.to_vec();
        roots.extend_from_slice(keep);
        collect(heap, &roots);
        job = Job::load(&slots).unwrap();
    }
}

fn one(output: Output) -> Value {
    match output {
        Output::One(value) => value,
        Output::Two(..) => panic!("two results"),
    }
}

#[test]
fn simple_operations_match_the_model() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    for x in samples() {
        for y in samples() {
            collect(&mut heap, &[]);
            let (a, b) = (int(&mut heap, x), int(&mut heap, y));
            assert_eq!(model(&heap, a), x);
            let h = &mut heap;
            let results = [
                (add(h, a, b).unwrap(), x + y),
                (sub(h, a, b).unwrap(), x - y),
                (and(h, a, b).unwrap(), x & y),
                (or(h, a, b).unwrap(), x | y),
                (xor(h, a, b).unwrap(), x ^ y),
                (neg(h, a).unwrap(), -x),
                (abs(h, a).unwrap(), x.abs()),
                (invert(h, a).unwrap(), !x),
            ];
            for (place, (result, expected)) in results.into_iter().enumerate() {
                assert_eq!(model(&heap, result), expected, "{place}: {x} {y}");
            }
            assert_eq!(compare(&heap, a, b), Ok(x.cmp(&y)), "{x} {y}");
            assert_eq!(eq(&heap, a, b), Ok(x == y));
            assert_eq!(truth(&heap, a), Ok(x != 0));
            assert_eq!(
                bit_length(&heap, a),
                Ok(128 - x.unsigned_abs().leading_zeros())
            );
        }
    }
}

#[test]
fn shifts_match_the_model() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    for x in samples() {
        collect(&mut heap, &[]);
        let a = int(&mut heap, x);
        for count in [0, 1, 30, 31, 32, 33, 63] {
            let n = int(&mut heap, count);
            let left = shl(&mut heap, a, n).unwrap();
            assert_eq!(model(&heap, left), x << count, "{x} << {count}");
        }
        for count in [0, 1, 30, 31, 32, 33, 64, 100] {
            let n = int(&mut heap, count);
            let right = shr(&mut heap, a, n).unwrap();
            assert_eq!(model(&heap, right), x >> count, "{x} >> {count}");
        }
    }
}

#[test]
fn shift_counts_that_fail() {
    let mut words = std::vec![0; 4096];
    let mut heap = Heap::new(&mut words).unwrap();
    let one = int(&mut heap, 1);
    let below = int(&mut heap, -1);
    let wide = int(&mut heap, 1 << 31);
    let huge = int(&mut heap, 1 << 30);
    let no = |error| Err(Failure::Error(error));
    assert_eq!(shl(&mut heap, one, below), no(IntError::NegativeShift));
    assert_eq!(shr(&mut heap, one, below), no(IntError::NegativeShift));
    assert_eq!(shr(&mut heap, one, wide), no(IntError::Overflow));
    assert_eq!(
        shl(&mut heap, one, huge),
        Err(Failure::Fault(Fault::NoSpace))
    );
    assert_eq!(shr(&mut heap, one, huge), Ok(int(&mut heap, 0)));
}

#[test]
fn products_and_quotients_match_the_model() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let pairs = samples()
        .into_iter()
        .flat_map(|x| samples().into_iter().map(move |y| (x, y)))
        .chain(HARD_DIVISIONS)
        .chain(HARD_DIVISIONS.map(|(x, y)| (-x, y)))
        .chain(HARD_DIVISIONS.map(|(x, y)| (x, -y)));
    for (x, y) in pairs {
        collect(&mut heap, &[]);
        let (a, b) = (int(&mut heap, x), int(&mut heap, y));
        let keep = [a, b];
        if let Some(product) = x.checked_mul(y) {
            let start = mul(&mut heap, a, b).unwrap();
            let result = one(run(&mut heap, start, 1, &keep));
            assert_eq!(model(&heap, result), product, "{x} * {y}");
        }
        if y == 0 {
            assert!(matches!(
                divmod(&mut heap, a, b),
                Err(Failure::Error(IntError::ZeroDivision))
            ));
            continue;
        }
        // `i128` rounds towards 0.
        let down = i128::from(x % y != 0 && (x < 0) != (y < 0));
        let (quotient, rest) = (x / y - down, x % y + down * y);
        let start = divmod(&mut heap, a, b).unwrap();
        let Output::Two(q, r) = run(&mut heap, start, 1, &keep) else {
            panic!("one result");
        };
        assert_eq!(model(&heap, q), quotient, "{x} // {y}");
        assert_eq!(model(&heap, r), rest, "{x} % {y}");
        let start = floor_div(&mut heap, a, b).unwrap();
        let q = one(run(&mut heap, start, usize::MAX, &keep));
        assert_eq!(model(&heap, q), quotient);
        let start = modulo(&mut heap, a, b).unwrap();
        let r = one(run(&mut heap, start, usize::MAX, &keep));
        assert_eq!(model(&heap, r), rest);
    }
}

/// A number of `len` digits with no pattern (xorshift).
fn random(heap: &mut Heap<'_>, seed: u32, len: usize, neg: bool) -> Value {
    let mut state = seed;
    let digits: Vec<u32> = (0..len)
        .map(|_| {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            state
        })
        .collect();
    big(heap, neg, &digits)
}

/// Longer than the pieces that the operations work in.
#[test]
fn long_numbers_divide_back_to_their_factors() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    for (long, short) in [(100, 70), (40, 33), (33, 1), (65, 2), (1, 90)] {
        for (a_neg, b_neg) in [(false, false), (false, true), (true, false), (true, true)] {
            collect(&mut heap, &[]);
            let a = random(&mut heap, 1, long, a_neg);
            let b = random(&mut heap, 2, short, b_neg);
            // A remainder with the sign of `b` and a smaller magnitude.
            let rest = int(&mut heap, if b_neg { -12345 } else { 12345 });
            let mut keep = std::vec![a, b, rest];
            let start = mul(&mut heap, a, b).unwrap();
            let product = one(run(&mut heap, start, 7, &keep));
            keep.push(product);
            let start = mul(&mut heap, b, a).unwrap();
            let again = one(run(&mut heap, start, usize::MAX, &keep));
            assert_eq!(eq(&heap, product, again), Ok(true));
            let sum = add(&mut heap, product, rest).unwrap();
            keep.push(sum);
            for budget in [1, usize::MAX] {
                let start = divmod(&mut heap, sum, b).unwrap();
                let Output::Two(q, r) = run(&mut heap, start, budget, &keep) else {
                    panic!("one result");
                };
                assert_eq!(eq(&heap, q, a), Ok(true), "{long} {short}");
                assert_eq!(eq(&heap, r, rest), Ok(true), "{long} {short}");
            }
        }
    }
}

#[test]
fn carries_run_through_many_digits() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let ones = big(&mut heap, false, &[u32::MAX; 90]);
    let one_value = int(&mut heap, 1);
    let next = add(&mut heap, ones, one_value).unwrap();
    assert_eq!(bit_length(&heap, next), Ok(90 * 32 + 1));
    let back = sub(&mut heap, next, one_value).unwrap();
    assert_eq!(eq(&heap, back, ones), Ok(true));
    // (2^n - 1)^2 = 2^(2n) - 2^(n+1) + 1
    let start = mul(&mut heap, ones, ones).unwrap();
    let square = one(run(&mut heap, start, 1, &[ones, next]));
    let high = int(&mut heap, 2 * 90 * 32);
    let low = int(&mut heap, 90 * 32 + 1);
    let high = shl(&mut heap, one_value, high).unwrap();
    let low = shl(&mut heap, one_value, low).unwrap();
    let expected = sub(&mut heap, high, low).unwrap();
    let expected = add(&mut heap, expected, one_value).unwrap();
    assert_eq!(eq(&heap, square, expected), Ok(true));
    let minus = neg(&mut heap, next).unwrap();
    let complement = invert(&mut heap, ones).unwrap();
    assert_eq!(eq(&heap, minus, complement), Ok(true));
    let both = and(&mut heap, minus, next).unwrap();
    assert_eq!(eq(&heap, both, next), Ok(true));
}

#[test]
fn powers_match_the_model() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let cases: [(i128, u32); 13] = [
        (0, 0),
        (0, 5),
        (1, 1000),
        (-1, 1001),
        (3, 70),
        (-3, 71),
        (2, 100),
        (-4, 31),
        (1 << 40, 3),
        ((1 << 31) + 1, 4),
        (-((1 << 40) + 5), 3),
        (10, 30),
        (12345, 1),
    ];
    for (x, e) in cases {
        collect(&mut heap, &[]);
        let (a, b) = (int(&mut heap, x), int(&mut heap, i128::from(e)));
        let start = pow(&mut heap, a, b).unwrap();
        let result = one(run(&mut heap, start, 1, &[a, b]));
        assert_eq!(model(&heap, result), x.pow(e), "{x} ** {e}");
    }
    let two = int(&mut heap, 2);
    let three = int(&mut heap, 3);
    let below = int(&mut heap, -1);
    let huge = int(&mut heap, 1 << 40);
    assert!(matches!(
        pow(&mut heap, two, below),
        Err(Failure::Error(IntError::NegativePower))
    ));
    for base in [two, three] {
        assert!(matches!(
            pow(&mut heap, base, huge),
            Err(Failure::Fault(Fault::NoSpace))
        ));
    }
}

/// `pow(a, e, m)` as `mpz_pow3_inpl` has it.
fn model_pow_mod(a: i128, e: i128, m: i128) -> i128 {
    if e < 0 || m.abs() == 1 {
        return 0;
    }
    if e == 0 {
        return if m < 0 { 1 + m } else { 1 };
    }
    let n = m.abs();
    let mut base = a.rem_euclid(n);
    let mut exponent = e;
    let mut result = 1;
    while exponent > 0 {
        if exponent & 1 != 0 {
            result = result * base % n;
        }
        base = base * base % n;
        exponent >>= 1;
    }
    if m < 0 && result != 0 {
        result - n
    } else {
        result
    }
}

#[test]
fn powers_with_a_modulus_match_the_model() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let numbers = [0, 1, -1, 2, -3, 1 << 30, -(1 << 33) - 7, (1 << 61) + 3];
    for x in numbers {
        for e in [-1, 0, 1, 2, 5, 65537, (1 << 40) + 1] {
            for m in numbers.into_iter().filter(|&m| m != 0) {
                collect(&mut heap, &[]);
                let a = int(&mut heap, x);
                let b = int(&mut heap, e);
                let c = int(&mut heap, m);
                let start = pow_mod(&mut heap, a, b, c).unwrap();
                let result = one(run(&mut heap, start, 1, &[a, b, c]));
                assert_eq!(
                    model(&heap, result),
                    model_pow_mod(x, e, m),
                    "pow({x}, {e}, {m})"
                );
            }
        }
    }
    let zero = int(&mut heap, 0);
    let two = int(&mut heap, 2);
    assert!(matches!(
        pow_mod(&mut heap, two, two, zero),
        Err(Failure::Error(IntError::ZeroModulus))
    ));
}

#[test]
fn a_long_power_with_a_modulus_is_the_power_modulo() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    for (base, modulus, m_neg) in [(3, 2, false), (2, 3, true), (5, 1, false)] {
        collect(&mut heap, &[]);
        let a = random(&mut heap, 3, base, true);
        let m = random(&mut heap, 4, modulus, m_neg);
        let e = int(&mut heap, 13);
        let mut keep = std::vec![a, m, e];
        let start = pow_mod(&mut heap, a, e, m).unwrap();
        let short = one(run(&mut heap, start, 1, &keep));
        keep.push(short);
        let start = pow(&mut heap, a, e).unwrap();
        let power = one(run(&mut heap, start, usize::MAX, &keep));
        keep.push(power);
        let start = modulo(&mut heap, power, m).unwrap();
        let expected = one(run(&mut heap, start, usize::MAX, &keep));
        assert_eq!(eq(&heap, short, expected), Ok(true));
    }
}

#[test]
fn a_start_without_room_runs_again() {
    let mut words = std::vec![0; 1024];
    let mut heap = Heap::new(&mut words).unwrap();
    let a = random(&mut heap, 5, 40, false);
    let b = random(&mut heap, 6, 20, false);
    // Leaves room for the first block of the division only.
    let free = heap.stats().free as usize;
    heap.alloc_uninit(free - 40).unwrap();
    assert!(matches!(
        divmod(&mut heap, a, b),
        Err(Failure::Fault(Fault::NoSpace))
    ));
    collect(&mut heap, &[a, b]);
    let start = divmod(&mut heap, a, b).unwrap();
    let Output::Two(q, r) = run(&mut heap, start, 1, &[a, b]) else {
        panic!("one result");
    };
    let keep = [a, b, q, r];
    let start = mul(&mut heap, q, b).unwrap();
    let product = one(run(&mut heap, start, usize::MAX, &keep));
    let back = add(&mut heap, product, r).unwrap();
    assert_eq!(eq(&heap, back, a), Ok(true));
}

#[test]
fn hashes_and_machine_words() {
    let mut words = std::vec![0; 4096];
    let mut heap = Heap::new(&mut words).unwrap();
    for (n, expected) in [
        (-1, -1),
        ((1 << 32) + 5, 5),
        (-(1 << 32) - 5, -5),
        // The bit above the small integers falls off.
        (1 << 31, 0),
        (1 << 30, -(1 << 30)),
    ] {
        let value = int(&mut heap, n);
        assert_eq!(hash(&heap, value), Ok(expected), "{n}");
    }
    for n in [
        i128::from(i64::MIN),
        i128::from(i64::MAX),
        i128::from(u64::MAX),
        i128::from(u32::MAX),
        -(1 << 31),
        -1,
        1 << 64,
    ] {
        let value = int(&mut heap, n);
        assert_eq!(to_i64(&heap, value), Ok(i64::try_from(n).ok()));
        assert_eq!(to_u64(&heap, value), Ok(u64::try_from(n).ok()));
        assert_eq!(to_i32(&heap, value), Ok(i32::try_from(n).ok()));
        assert_eq!(to_u32(&heap, value), Ok(u32::try_from(n).ok()));
    }
    let lowest = from_i64(&mut heap, i64::MIN).unwrap();
    assert_eq!(model(&heap, lowest), i128::from(i64::MIN));
}

#[test]
fn floats_in_both_directions() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let mut numbers = samples();
    // Above half of the last place only because of a digit far below.
    numbers.extend([(1 << 40) + (1 << 16) + 1, (1 << 100) + (1 << 76) + 1]);
    // Ties go to the even neighbour.
    numbers.extend([(1 << 24) + 1, (1 << 24) + 3, i128::MAX, -(1 << 90) - 1]);
    for n in numbers {
        collect(&mut heap, &[]);
        let value = int(&mut heap, n);
        assert_eq!(to_f32(&heap, value), Ok(n as f32), "{n}");
    }
    let one_value = int(&mut heap, 1);
    let count = int(&mut heap, 200);
    let beyond = shl(&mut heap, one_value, count).unwrap();
    assert_eq!(to_f32(&heap, beyond), Ok(f32::INFINITY));
    let below = neg(&mut heap, beyond).unwrap();
    assert_eq!(to_f32(&heap, below), Ok(f32::NEG_INFINITY));
    for x in [
        0.0_f32, -0.5, 0.9, 1.5, -2.5, 8388607.5, 16777216.0, 1.0e9, -1.1e9, 3.0e18, 1.0e19,
        -9.9e27, 1.0e38,
    ] {
        let value = from_f32(&mut heap, x).unwrap();
        assert_eq!(model(&heap, value), x as i128, "{x}");
    }
    let no = |error| Err(Failure::Error(error));
    assert_eq!(from_f32(&mut heap, f32::NAN), no(IntError::NanToInt));
    assert_eq!(
        from_f32(&mut heap, f32::NEG_INFINITY),
        no(IntError::InfinityToInt)
    );
}

#[test]
fn bytes_in_both_directions() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    for n in samples() {
        collect(&mut heap, &[]);
        let value = int(&mut heap, n);
        for little in [false, true] {
            let out = to_bytes(&mut heap, value, 12, little, true).unwrap();
            let all = if little {
                n.to_le_bytes()
            } else {
                n.to_be_bytes()
            };
            let expected = if little { &all[..12] } else { &all[4..] };
            assert_eq!(bytes_of(&heap, out), Ok(expected), "{n}");
            if n >= 0 {
                let back = from_bytes(&mut heap, out, little).unwrap();
                assert_eq!(model(&heap, back), n);
            }
        }
    }
    let no = |error| Err(Failure::Error(error));
    for (n, len, signed, result) in [
        (256, 1, false, no(IntError::BytesOverflow(1))),
        (-1, 4, false, no(IntError::NegativeUnsigned)),
        (-1, 0, true, no(IntError::BytesOverflow(0))),
        (128, 1, true, no(IntError::BytesOverflow(1))),
        (1 << 31, 4, true, no(IntError::BytesOverflow(4))),
        (1 << 32, 4, false, no(IntError::BytesOverflow(4))),
    ] {
        let value = int(&mut heap, n);
        assert_eq!(
            to_bytes(&mut heap, value, len, false, signed),
            result,
            "{n}"
        );
    }
    // As MicroPython, which does not see that the sign is lost.
    let value = int(&mut heap, 1 << 39);
    let out = to_bytes(&mut heap, value, 5, false, true).unwrap();
    assert_eq!(bytes_of(&heap, out), Ok(&[0x80, 0, 0, 0, 0][..]));
    let zeros = new_bytes(&mut heap, &[0; 40]).unwrap();
    assert_eq!(from_bytes(&mut heap, zeros, false), Ok(int(&mut heap, 0)));
}

/// Runs a parse as a frame would, with a collection after every step.
fn run_parse(
    heap: &mut Heap<'_>,
    text: Value,
    base: u32,
    budget: usize,
    keep: &[Value],
) -> Result<Value, Failure> {
    let mut job = match parse(heap, text, base)? {
        Begun::Done(value) => return Ok(value),
        Begun::Job(job) => job,
    };
    loop {
        let done = job.step(heap, &mut Budget::new(budget))?;
        let slots = job.save()?;
        if let Some(value) = done {
            return Ok(value);
        }
        let mut roots = slots.to_vec();
        roots.push(text);
        roots.extend_from_slice(keep);
        collect(heap, &roots);
        job = Parse::load(&slots)?;
    }
}

fn run_to_str(heap: &mut Heap<'_>, value: Value, style: Style, budget: usize) -> String {
    let out = match to_str(heap, value, style).unwrap() {
        Begun::Done(out) => out,
        Begun::Job(mut job) => loop {
            let done = job.step(heap, &mut Budget::new(budget)).unwrap();
            let slots = job.save().unwrap();
            if let Some(out) = done {
                assert_eq!(job.step(heap, &mut Budget::new(budget)), Ok(Some(out)));
                break out;
            }
            let mut roots = slots.to_vec();
            roots.push(value);
            collect(heap, &roots);
            job = ToStr::load(&slots).unwrap();
        },
    };
    String::from_utf8(str_bytes(heap, out).unwrap().to_vec()).unwrap()
}

fn read(heap: &mut Heap<'_>, text: &str, base: u32) -> Result<i128, IntError> {
    let text = new_str(heap, text.as_bytes()).unwrap().unwrap();
    match run_parse(heap, text, base, 1, &[]) {
        Ok(value) => Ok(model(heap, value)),
        Err(Failure::Error(error)) => Err(error),
        Err(Failure::Fault(fault)) => panic!("{fault:?}"),
    }
}

/// `digits` with `separator` between groups of `len`, counted from the right.
fn grouped(digits: &str, len: usize, separator: char) -> String {
    let mut out = String::new();
    for (at, digit) in digits.chars().enumerate() {
        if at != 0 && (digits.len() - at).is_multiple_of(len) {
            out.push(separator);
        }
        out.push(digit);
    }
    out
}

fn style(base: u8, upper: bool, prefix: bool, group: Option<u8>) -> Style {
    Style {
        base,
        upper,
        prefix,
        group,
        sign: true,
    }
}

#[test]
fn short_numbers_in_both_directions() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    for n in samples() {
        collect(&mut heap, &[]);
        let sign = if n < 0 { "-" } else { "" };
        let m = n.unsigned_abs();
        for (base, prefix, digits) in [
            (2, "0b", format!("{m:b}")),
            (8, "0o", format!("{m:o}")),
            (10, "", format!("{m}")),
            (16, "0x", format!("{m:x}")),
        ] {
            // Made again, because reading a long text collects.
            let value = int(&mut heap, n);
            let text = run_to_str(&mut heap, value, style(base, false, true, None), 1);
            assert_eq!(text, format!("{sign}{prefix}{digits}"), "{n}");
            assert_eq!(read(&mut heap, &text, 0), Ok(n), "{text}");
            let bare = format!("{sign}{digits}");
            assert_eq!(read(&mut heap, &bare, u32::from(base)), Ok(n), "{bare}");
        }
    }
    let value = int(&mut heap, -0xabc_def0_1234);
    let upper = run_to_str(&mut heap, value, style(16, true, true, Some(b'_')), 1);
    assert_eq!(upper, "-0XABC_DEF0_1234");
    let commas = run_to_str(&mut heap, value, style(10, false, false, Some(b',')), 1);
    assert_eq!(commas, format!("-{}", grouped("11806310404660", 3, ',')));
    let bare = Style {
        sign: false,
        ..Style::DECIMAL
    };
    assert_eq!(run_to_str(&mut heap, value, bare, 1), "11806310404660");
    let zero = int(&mut heap, 0);
    let text = run_to_str(&mut heap, zero, style(16, false, true, Some(b'_')), 1);
    assert_eq!(text, "0x0");
}

#[test]
fn the_forms_that_micropython_reads() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let h = &mut heap;
    assert_eq!(read(h, "  +0x_1f \t\n", 0), Ok(31));
    assert_eq!(read(h, "-0O17", 8), Ok(-15));
    assert_eq!(read(h, "0b1", 16), Ok(0xb1));
    assert_eq!(read(h, "zZ", 36), Ok(35 * 36 + 35));
    assert_eq!(read(h, "1_000", 10), Ok(1000));
    assert_eq!(read(h, "_", 10), Ok(0));
    assert_eq!(read(h, "00", 0), Ok(0));
    assert_eq!(read(h, "010", 10), Ok(10));
    assert_eq!(read(h, "-0", 0), Ok(0));
    for (text, base, shown) in [
        ("", 10, 10),
        ("  ", 0, 10),
        ("-", 10, 10),
        ("01", 0, 0),
        ("0x", 0, 16),
        ("0x1g", 0, 16),
        ("12 3", 10, 10),
        ("+-1", 10, 10),
        // `_` only in a small number.
        ("1_000_000_000_000", 10, 10),
    ] {
        assert_eq!(
            read(h, text, base),
            Err(IntError::Syntax(shown)),
            "{text:?}"
        );
    }
    assert_eq!(read(h, "1", 1), Err(IntError::Base));
    assert_eq!(read(h, "1", 37), Err(IntError::Base));
}

/// Texts that are read and written in steps.
#[test]
fn long_numbers_in_both_directions() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let ten = int(&mut heap, 10);
    let count = int(&mut heap, 400);
    let start = pow(&mut heap, ten, count).unwrap();
    let power = one(run(&mut heap, start, usize::MAX, &[]));
    let digits = format!("1{}", "0".repeat(400));
    for budget in [1, usize::MAX] {
        let text = run_to_str(&mut heap, power, Style::DECIMAL, budget);
        assert_eq!(text, digits);
        let text = run_to_str(
            &mut heap,
            power,
            style(10, false, false, Some(b',')),
            budget,
        );
        assert_eq!(text, grouped(&digits, 3, ','));
    }
    let text = new_str(&mut heap, format!("  -{digits}  ").as_bytes())
        .unwrap()
        .unwrap();
    for budget in [1, usize::MAX] {
        let value = run_parse(&mut heap, text, 10, budget, &[power]).unwrap();
        let back = neg(&mut heap, value).unwrap();
        assert_eq!(eq(&heap, back, power), Ok(true));
    }
    // All bits set: 1200 of them are 300 hex, 400 octal and 1200 binary
    // digits.
    let ones = big(&mut heap, true, &[u32::MAX; 37]);
    let count = int(&mut heap, 16);
    let low = big(&mut heap, false, &[0xffff]);
    let ones = {
        let high = shl(&mut heap, ones, count).unwrap();
        sub(&mut heap, high, low).unwrap()
    };
    for (base, symbol, len, group) in [(16, "f", 300, 4), (8, "7", 400, 4), (2, "1", 1200, 4)] {
        let digits = symbol.repeat(len);
        let text = run_to_str(&mut heap, ones, style(base, false, false, None), 1);
        assert_eq!(text, format!("-{digits}"), "{base}");
        let text = run_to_str(&mut heap, ones, style(base, false, false, Some(b'_')), 1);
        assert_eq!(text, format!("-{}", grouped(&digits, group, '_')), "{base}");
        let text = new_str(&mut heap, format!("-{digits}").as_bytes())
            .unwrap()
            .unwrap();
        let value = run_parse(&mut heap, text, u32::from(base), 1, &[ones]).unwrap();
        assert_eq!(eq(&heap, value, ones), Ok(true), "{base}");
    }
}

#[test]
fn every_base_comes_back() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    for len in [3, 4, 9, 40] {
        collect(&mut heap, &[]);
        let value = random(&mut heap, 7, len, len % 2 == 0);
        for base in [2, 8, 10, 16] {
            let text = run_to_str(&mut heap, value, style(base, false, true, None), 1);
            let text = new_str(&mut heap, text.as_bytes()).unwrap().unwrap();
            let back = run_parse(&mut heap, text, 0, 1, &[value]).unwrap();
            assert_eq!(eq(&heap, back, value), Ok(true), "{len} {base}");
        }
    }
}

#[test]
fn white_space_in_front_and_behind() {
    let mut words = std::vec![0; WORDS];
    let mut heap = Heap::new(&mut words).unwrap();
    let front = format!("{}\t\n", " ".repeat(70));
    let behind = format!("\r\n{}", " ".repeat(70));
    let digits = "123456789".repeat(10);
    let bare = new_str(&mut heap, digits.as_bytes()).unwrap().unwrap();
    let expected = run_parse(&mut heap, bare, 10, 1, &[]).unwrap();
    let text = format!("{front}-{digits}{behind}");
    let text = new_str(&mut heap, text.as_bytes()).unwrap().unwrap();
    let value = run_parse(&mut heap, text, 10, 1, &[expected]).unwrap();
    let back = neg(&mut heap, value).unwrap();
    assert_eq!(eq(&heap, back, expected), Ok(true));
    let short = format!("{front}42{behind}");
    assert_eq!(read(&mut heap, &short, 0), Ok(42));
    let junk = format!("12{behind}x");
    assert_eq!(read(&mut heap, &junk, 10), Err(IntError::Syntax(10)));
    let junk = format!("{front}12{behind}x{behind}");
    assert_eq!(read(&mut heap, &junk, 16), Err(IntError::Syntax(16)));
    assert_eq!(read(&mut heap, &front, 0), Err(IntError::Syntax(10)));
}

/// Leaves `left` words free, in one unrooted block that a collection frees. The
/// free words have to be in one piece, so each scenario has a heap of its own.
fn fill(heap: &mut Heap<'_>, left: usize) {
    let free = heap.stats().free as usize;
    heap.alloc_uninit(free - left).unwrap();
}

/// 360 digits, which are read in several pieces and are a job to write.
fn many_digits() -> String {
    "123456789".repeat(40)
}

#[test]
fn a_text_without_room_for_it_is_written_again() {
    let mut words = std::vec![0; 4096];
    let mut heap = Heap::new(&mut words).unwrap();
    let value = random(&mut heap, 8, 40, false);
    // Room for the copy of the number, but not for the text.
    fill(&mut heap, 60);
    assert!(matches!(
        to_str(&mut heap, value, Style::DECIMAL),
        Err(Fault::NoSpace)
    ));
    collect(&mut heap, &[value]);
    let text = run_to_str(&mut heap, value, Style::DECIMAL, 1);
    let source = new_str(&mut heap, text.as_bytes()).unwrap().unwrap();
    let back = run_parse(&mut heap, source, 10, 1, &[value]).unwrap();
    assert_eq!(eq(&heap, back, value), Ok(true));
}

#[test]
fn a_text_without_room_for_its_number_is_read_again() {
    let mut words = std::vec![0; 4096];
    let mut heap = Heap::new(&mut words).unwrap();
    let digits = many_digits();
    let source = new_str(&mut heap, digits.as_bytes()).unwrap().unwrap();
    // Not even the block of the digits.
    fill(&mut heap, 40);
    assert!(matches!(
        parse(&mut heap, source, 10),
        Err(Failure::Fault(Fault::NoSpace))
    ));
    collect(&mut heap, &[source]);
    let value = run_parse(&mut heap, source, 10, 1, &[]).unwrap();
    assert_eq!(run_to_str(&mut heap, value, Style::DECIMAL, 1), digits);
}

#[test]
fn white_space_takes_no_memory_for_a_number() {
    let mut words = std::vec![0; 4096];
    let mut heap = Heap::new(&mut words).unwrap();
    let blank = new_str(&mut heap, &[b' '; 200]).unwrap().unwrap();
    let mut seven = [b' '; 200];
    seven[100] = b'7';
    let seven = new_str(&mut heap, &seven).unwrap().unwrap();
    fill(&mut heap, 8);
    assert!(matches!(
        parse(&mut heap, blank, 10),
        Err(Failure::Error(IntError::Syntax(10)))
    ));
    assert!(matches!(
        parse(&mut heap, seven, 10),
        Ok(Begun::Done(n)) if Some(n) == Value::int(7)
    ));
}

#[test]
fn writing_goes_on_after_an_allocation_that_fails() {
    let mut words = std::vec![0; 4096];
    let mut heap = Heap::new(&mut words).unwrap();
    let value = random(&mut heap, 9, 40, true);
    let Ok(Begun::Job(mut job)) = to_str(&mut heap, value, Style::DECIMAL) else {
        panic!("no job");
    };
    let mut budget = Budget::new(1);
    assert_eq!(job.step(&mut heap, &mut budget), Ok(None));
    assert!(budget.is_spent());
    let slots = job.save().unwrap();
    // The frame needs memory between two steps and has none.
    fill(&mut heap, 8);
    assert_eq!(heap.alloc_uninit(16), Err(Fault::NoSpace));
    let mut roots = slots.to_vec();
    roots.push(value);
    collect(&mut heap, &roots);
    heap.alloc_uninit(16).unwrap();
    let mut job = ToStr::load(&slots).unwrap();
    // The move of the digits is a step of its own.
    let out = loop {
        if let Some(out) = job.step(&mut heap, &mut Budget::new(usize::MAX)).unwrap() {
            break out;
        }
    };
    let text = String::from_utf8(str_bytes(&heap, out).unwrap().to_vec()).unwrap();
    assert_eq!(
        text,
        run_to_str(&mut heap, value, Style::DECIMAL, usize::MAX)
    );
}

#[test]
fn reading_goes_on_after_an_allocation_that_fails() {
    let mut words = std::vec![0; 4096];
    let mut heap = Heap::new(&mut words).unwrap();
    let digits = many_digits();
    let source = new_str(&mut heap, digits.as_bytes()).unwrap().unwrap();
    let Ok(Begun::Job(mut job)) = parse(&mut heap, source, 10) else {
        panic!("no job");
    };
    let mut budget = Budget::new(1);
    assert!(matches!(job.step(&mut heap, &mut budget), Ok(None)));
    assert!(budget.is_spent());
    let slots = job.save().unwrap();
    fill(&mut heap, 8);
    assert_eq!(heap.alloc_uninit(16), Err(Fault::NoSpace));
    let mut roots = slots.to_vec();
    roots.push(source);
    collect(&mut heap, &roots);
    heap.alloc_uninit(16).unwrap();
    let mut job = Parse::load(&slots).unwrap();
    let mut budget = Budget::new(usize::MAX);
    let value = job.step(&mut heap, &mut budget).unwrap().unwrap();
    assert!(budget.used() > 0);
    assert_eq!(run_to_str(&mut heap, value, Style::DECIMAL, 1), digits);
}
