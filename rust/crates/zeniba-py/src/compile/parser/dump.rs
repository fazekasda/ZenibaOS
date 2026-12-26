//! A tree as text, in the form of `mp_parse_node_print` with the names of the
//! rules. The address of an object is left out.

extern crate std;

use std::format;
use std::string::{String, ToString};
use std::vec::Vec;

use crate::compile::Rule;
use crate::compile::lexer::TokenKind;
use crate::compile::node::{self, Node};
use crate::heap::{Heap, Kind};
use crate::int::{self, Begun, Style};
use crate::string::{INTERNED, str_bytes};
use crate::{Class, Constant, Value};

/// The number that MicroPython gives a token. Ours has three more kinds of
/// errors, and MicroPython has one more keyword, `__debug__`.
fn token_number(kind: TokenKind) -> u32 {
    let number = kind as u32;
    if number <= TokenKind::KwTrue as u32 {
        number - 3
    } else {
        number - 2
    }
}

fn text(heap: &Heap<'_>, value: Value) -> String {
    String::from_utf8_lossy(str_bytes(heap, value).unwrap()).into_owned()
}

fn is_name(heap: &Heap<'_>, value: Value) -> bool {
    match value.class() {
        Class::Name(_) => true,
        Class::Ref(_) => {
            heap.kind(value) == Ok(Kind::Str) && heap.flags(value).unwrap() & INTERNED != 0
        }
        _ => false,
    }
}

/// The `repr` of the object of a literal, as far as the tests need it.
fn repr(heap: &mut Heap<'_>, value: Value) -> String {
    match value.class() {
        Class::Int(number) => number.to_string(),
        Class::Constant(constant) => match constant {
            Constant::None => "None".to_string(),
            Constant::True => "True".to_string(),
            Constant::False => "False".to_string(),
            Constant::Ellipsis => "Ellipsis".to_string(),
            Constant::EmptyTuple => "()".to_string(),
            other => panic!("{other:?} in a tree"),
        },
        Class::Name(_) => format!("'{}'", text(heap, value)),
        _ => match heap.kind(value).unwrap() {
            Kind::Str => format!("'{}'", text(heap, value)),
            Kind::Bytes => format!("b'{}'", String::from_utf8_lossy(heap.bytes(value).unwrap())),
            Kind::Tuple => {
                let items: Vec<_> = heap.values(value).unwrap().iter().collect();
                let parts: Vec<_> = items.iter().map(|&item| repr(heap, item)).collect();
                match parts.len() {
                    1 => format!("({},)", parts[0]),
                    _ => format!("({})", parts.join(", ")),
                }
            }
            Kind::Float => {
                let text = crate::format::float_repr(crate::float::get(heap, value).unwrap());
                String::from_utf8_lossy(text.as_bytes()).into_owned()
            }
            Kind::BigInt => {
                let style = Style {
                    base: 10,
                    upper: false,
                    prefix: false,
                    group: None,
                    sign: true,
                };
                let text = match int::to_str(heap, value, style).unwrap() {
                    Begun::Done(text) => text,
                    Begun::Job(mut job) => loop {
                        if let Some(text) = job.step(heap, &mut int::Budget::new(1000)).unwrap() {
                            break text;
                        }
                    },
                };
                self::text(heap, text)
            }
            other => panic!("{other:?} in a tree"),
        },
    }
}

/// One line for each node, with `[line]` in front of a branch.
pub(super) fn dump(heap: &mut Heap<'_>, root: Value) -> String {
    let mut out = String::new();
    // The nodes that are left, the next one last, with their indentation.
    let mut left = std::vec![(root, 0)];
    while let Some((value, indent)) = left.pop() {
        let mut line = None;
        let what = match node::node(heap, value).unwrap() {
            Node::Null => "NULL".to_string(),
            Node::Int(number) => format!("int({number})"),
            Node::Name(name) => format!("id({})", text(heap, name)),
            Node::Token(kind) => format!("tok({})", token_number(kind)),
            Node::Branch(branch) if branch.rule == Rule::ConstObject => {
                let object = node::child(heap, value, 0).unwrap();
                if is_name(heap, object) {
                    // MicroPython has a leaf here.
                    format!("str({})", text(heap, object))
                } else {
                    line = Some(branch.line);
                    format!("literal const={}", repr(heap, object))
                }
            }
            Node::Branch(branch) => {
                line = Some(branch.line);
                for index in (0..branch.len).rev() {
                    left.push((node::child(heap, value, index).unwrap(), indent + 2));
                }
                let name = branch.rule.def().unwrap().name;
                format!("{name}({}) (n={})", branch.rule as u32, branch.len)
            }
        };
        let front = line.map_or("       ".to_string(), |line| format!("[{line:4}] "));
        out += &format!("{front}{:indent$}{what}\n", "");
    }
    out
}
