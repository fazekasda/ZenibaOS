//! The compiler: from Python source to bytecode: the lexer, the parser and,
//! so far, part of the code generator.

pub mod codegen;
mod grammar;
pub mod lexer;
pub mod node;
pub mod parser;

pub use grammar::Rule;
