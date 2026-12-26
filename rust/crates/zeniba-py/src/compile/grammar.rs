//! MicroPython's grammar (`py/grammar.h`) as a table, with the features that
//! the badge's MicroPython has. The rules have MicroPython's numbers: first
//! those that the compiler has a function for, then `const_object`, then the
//! others.

// Origin: https://github.com/micropython/micropython/blob/1befe939e149fee32bcdafd8e0a85b7888320817/py/grammar.h, MIT.
// Copyright (c) 2013-2020 Damien P. George

use super::lexer::TokenKind as T;

/// How a rule is matched.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Act {
    /// One of the arguments.
    Or,
    /// All arguments in turn.
    And,
    /// As `And`, but a node with one child is that child.
    AndIdent,
    /// As `And`, with an empty child at the end, which the compiler uses.
    AndBlank,
    /// `item+`.
    OneOrMore,
    /// `item (separator item)*`.
    List,
    /// `item (separator item)* [separator]`.
    ListWithEnd,
}

/// What a rule matches at one place.
#[derive(Clone, Copy, Debug)]
pub(super) enum Arg {
    Token(T),
    Rule(Rule),
    Optional(Rule),
}

const fn t(kind: T) -> Arg {
    Arg::Token(kind)
}

const fn r(rule: Rule) -> Arg {
    Arg::Rule(rule)
}

const fn o(rule: Rule) -> Arg {
    Arg::Optional(rule)
}

pub(super) struct Def {
    #[cfg_attr(not(test), expect(dead_code, reason = "the dump of the tests"))]
    pub name: &'static str,
    pub act: Act,
    pub args: &'static [Arg],
}

macro_rules! grammar {
    ($($rule:ident $name:literal $act:ident [$($arg:expr),*],)*) => {
        /// A rule of the grammar, and the kind of a node of the tree.
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        #[repr(u8)]
        pub enum Rule {
            $($rule,)*
        }

        impl Rule {
            const ALL: &[Self] = &[$(Self::$rule,)*];

            pub(super) fn from_number(number: u32) -> Option<Self> {
                Self::ALL.get(number as usize).copied()
            }

            pub(super) fn def(self) -> Option<&'static Def> {
                DEFS.get(self as usize)
            }
        }

        const DEFS: &[Def] = &[$(Def {
            name: $name,
            act: Act::$act,
            args: &[$($arg),*],
        },)*];
    };
}

use Rule as R;

grammar! {
    FileInput "file_input" AndIdent [o(R::FileInput2)],
    FileInput2 "file_input_2" OneOrMore [r(R::FileInput3)],
    Decorated "decorated" AndIdent [r(R::Decorators), r(R::DecoratedBody)],
    Funcdef "funcdef" AndBlank [t(T::KwDef), t(T::Name), t(T::DelParenOpen), o(R::Typedargslist), t(T::DelParenClose), o(R::Funcdefrettype), t(T::DelColon), r(R::Suite)],
    SimpleStmt2 "simple_stmt_2" ListWithEnd [r(R::SmallStmt), t(T::DelSemicolon)],
    ExprStmt "expr_stmt" And [r(R::TestlistStarExpr), o(R::ExprStmt2)],
    TestlistStarExpr "testlist_star_expr" ListWithEnd [r(R::TestlistStarExpr2), t(T::DelComma)],
    DelStmt "del_stmt" And [t(T::KwDel), r(R::Exprlist)],
    PassStmt "pass_stmt" And [t(T::KwPass)],
    BreakStmt "break_stmt" And [t(T::KwBreak)],
    ContinueStmt "continue_stmt" And [t(T::KwContinue)],
    ReturnStmt "return_stmt" And [t(T::KwReturn), o(R::Testlist)],
    YieldStmt "yield_stmt" And [r(R::YieldExpr)],
    RaiseStmt "raise_stmt" And [t(T::KwRaise), o(R::RaiseStmtArg)],
    ImportName "import_name" And [t(T::KwImport), r(R::DottedAsNames)],
    ImportFrom "import_from" And [t(T::KwFrom), r(R::ImportFrom2), t(T::KwImport), r(R::ImportFrom3)],
    GlobalStmt "global_stmt" And [t(T::KwGlobal), r(R::NameList)],
    NonlocalStmt "nonlocal_stmt" And [t(T::KwNonlocal), r(R::NameList)],
    AssertStmt "assert_stmt" And [t(T::KwAssert), r(R::Test), o(R::AssertStmtExtra)],
    AsyncStmt "async_stmt" And [t(T::KwAsync), r(R::AsyncStmt2)],
    IfStmt "if_stmt" And [t(T::KwIf), r(R::NamedexprTest), t(T::DelColon), r(R::Suite), o(R::IfStmtElifList), o(R::ElseStmt)],
    WhileStmt "while_stmt" And [t(T::KwWhile), r(R::NamedexprTest), t(T::DelColon), r(R::Suite), o(R::ElseStmt)],
    ForStmt "for_stmt" And [t(T::KwFor), r(R::Exprlist), t(T::KwIn), r(R::Testlist), t(T::DelColon), r(R::Suite), o(R::ElseStmt)],
    TryStmt "try_stmt" And [t(T::KwTry), t(T::DelColon), r(R::Suite), r(R::TryStmt2)],
    WithStmt "with_stmt" And [t(T::KwWith), r(R::WithStmtList), t(T::DelColon), r(R::Suite)],
    SuiteBlockStmts "suite_block_stmts" OneOrMore [r(R::Stmt)],
    NamedexprTest "namedexpr_test" AndIdent [r(R::Test), o(R::NamedexprTest2)],
    TestIfExpr "test_if_expr" AndIdent [r(R::OrTest), o(R::TestIfElse)],
    Lambdef "lambdef" AndBlank [t(T::KwLambda), o(R::Varargslist), t(T::DelColon), r(R::Test)],
    LambdefNocond "lambdef_nocond" AndBlank [t(T::KwLambda), o(R::Varargslist), t(T::DelColon), r(R::TestNocond)],
    OrTest "or_test" List [r(R::AndTest), t(T::KwOr)],
    AndTest "and_test" List [r(R::NotTest), t(T::KwAnd)],
    NotTest2 "not_test_2" And [t(T::KwNot), r(R::NotTest)],
    Comparison "comparison" List [r(R::Expr), r(R::CompOp)],
    StarExpr "star_expr" And [t(T::OpStar), r(R::Expr)],
    Expr "expr" List [r(R::XorExpr), t(T::OpPipe)],
    XorExpr "xor_expr" List [r(R::AndExpr), t(T::OpCaret)],
    AndExpr "and_expr" List [r(R::ShiftExpr), t(T::OpAmpersand)],
    ShiftExpr "shift_expr" List [r(R::ArithExpr), r(R::ShiftOp)],
    ArithExpr "arith_expr" List [r(R::Term), r(R::ArithOp)],
    Term "term" List [r(R::Factor), r(R::TermOp)],
    Factor2 "factor_2" AndIdent [r(R::FactorOp), r(R::Factor)],
    Power "power" AndIdent [r(R::AtomExpr), o(R::PowerDblStar)],
    AtomExprAwait "atom_expr_await" And [t(T::KwAwait), r(R::Atom), o(R::AtomExprTrailers)],
    AtomExprNormal "atom_expr_normal" AndIdent [r(R::Atom), o(R::AtomExprTrailers)],
    AtomParen "atom_paren" And [t(T::DelParenOpen), o(R::Atom2b), t(T::DelParenClose)],
    AtomBracket "atom_bracket" And [t(T::DelBracketOpen), o(R::TestlistComp), t(T::DelBracketClose)],
    AtomBrace "atom_brace" And [t(T::DelBraceOpen), o(R::Dictorsetmaker), t(T::DelBraceClose)],
    TrailerParen "trailer_paren" And [t(T::DelParenOpen), o(R::Arglist), t(T::DelParenClose)],
    TrailerBracket "trailer_bracket" And [t(T::DelBracketOpen), r(R::Subscriptlist), t(T::DelBracketClose)],
    TrailerPeriod "trailer_period" And [t(T::DelPeriod), t(T::Name)],
    Subscriptlist "subscriptlist" ListWithEnd [r(R::Subscript), t(T::DelComma)],
    Subscript2 "subscript_2" AndIdent [r(R::Test), o(R::Subscript3)],
    Subscript3 "subscript_3" And [t(T::DelColon), o(R::Subscript3b)],
    Testlist "testlist" ListWithEnd [r(R::Test), t(T::DelComma)],
    DictorsetmakerItem "dictorsetmaker_item" AndIdent [r(R::Test), o(R::GenericColonTest)],
    Classdef "classdef" AndBlank [t(T::KwClass), t(T::Name), o(R::Classdef2), t(T::DelColon), r(R::Suite)],
    YieldExpr "yield_expr" And [t(T::KwYield), o(R::YieldArg)],
    ConstObject "const_object" And [],
    GenericColonTest "generic_colon_test" AndIdent [t(T::DelColon), r(R::Test)],
    GenericEqualTest "generic_equal_test" AndIdent [t(T::DelEqual), r(R::Test)],
    SingleInput "single_input" Or [t(T::Newline), r(R::SimpleStmt), r(R::CompoundStmt)],
    FileInput3 "file_input_3" Or [t(T::Newline), r(R::Stmt)],
    EvalInput "eval_input" And [r(R::Testlist), r(R::EvalInput2)],
    EvalInput2 "eval_input_2" And [t(T::Newline)],
    Decorator "decorator" And [t(T::OpAt), r(R::DottedName), o(R::TrailerParen), t(T::Newline)],
    Decorators "decorators" OneOrMore [r(R::Decorator)],
    DecoratedBody "decorated_body" Or [r(R::Classdef), r(R::Funcdef), r(R::AsyncFuncdef)],
    AsyncFuncdef "async_funcdef" And [t(T::KwAsync), r(R::Funcdef)],
    Funcdefrettype "funcdefrettype" AndIdent [t(T::DelMinusMore), r(R::Test)],
    Typedargslist "typedargslist" ListWithEnd [r(R::TypedargslistItem), t(T::DelComma)],
    TypedargslistItem "typedargslist_item" Or [t(T::OpSlash), r(R::TypedargslistName), r(R::TypedargslistStar), r(R::TypedargslistDblStar)],
    TypedargslistName "typedargslist_name" AndIdent [t(T::Name), o(R::GenericColonTest), o(R::GenericEqualTest)],
    TypedargslistStar "typedargslist_star" And [t(T::OpStar), o(R::Tfpdef)],
    TypedargslistDblStar "typedargslist_dbl_star" And [t(T::OpDblStar), t(T::Name), o(R::GenericColonTest)],
    Tfpdef "tfpdef" And [t(T::Name), o(R::GenericColonTest)],
    Varargslist "varargslist" ListWithEnd [r(R::VarargslistItem), t(T::DelComma)],
    VarargslistItem "varargslist_item" Or [t(T::OpSlash), r(R::VarargslistName), r(R::VarargslistStar), r(R::VarargslistDblStar)],
    VarargslistName "varargslist_name" AndIdent [t(T::Name), o(R::GenericEqualTest)],
    VarargslistStar "varargslist_star" And [t(T::OpStar), o(R::Vfpdef)],
    VarargslistDblStar "varargslist_dbl_star" And [t(T::OpDblStar), t(T::Name)],
    Vfpdef "vfpdef" AndIdent [t(T::Name)],
    Stmt "stmt" Or [r(R::CompoundStmt), r(R::SimpleStmt)],
    SimpleStmt "simple_stmt" AndIdent [r(R::SimpleStmt2), t(T::Newline)],
    SmallStmt "small_stmt" Or [r(R::DelStmt), r(R::PassStmt), r(R::FlowStmt), r(R::ImportStmt), r(R::GlobalStmt), r(R::NonlocalStmt), r(R::AssertStmt), r(R::ExprStmt)],
    ExprStmt2 "expr_stmt_2" Or [r(R::Annassign), r(R::ExprStmtAugassign), r(R::ExprStmtAssignList)],
    ExprStmtAugassign "expr_stmt_augassign" AndIdent [r(R::Augassign), r(R::ExprStmt6)],
    ExprStmtAssignList "expr_stmt_assign_list" OneOrMore [r(R::ExprStmtAssign)],
    ExprStmtAssign "expr_stmt_assign" AndIdent [t(T::DelEqual), r(R::ExprStmt6)],
    ExprStmt6 "expr_stmt_6" Or [r(R::YieldExpr), r(R::TestlistStarExpr)],
    TestlistStarExpr2 "testlist_star_expr_2" Or [r(R::StarExpr), r(R::Test)],
    Annassign "annassign" And [t(T::DelColon), r(R::Test), o(R::ExprStmtAssign)],
    Augassign "augassign" Or [t(T::DelPlusEqual), t(T::DelMinusEqual), t(T::DelStarEqual), t(T::DelAtEqual), t(T::DelSlashEqual), t(T::DelPercentEqual), t(T::DelAmpersandEqual), t(T::DelPipeEqual), t(T::DelCaretEqual), t(T::DelDblLessEqual), t(T::DelDblMoreEqual), t(T::DelDblStarEqual), t(T::DelDblSlashEqual)],
    FlowStmt "flow_stmt" Or [r(R::BreakStmt), r(R::ContinueStmt), r(R::ReturnStmt), r(R::RaiseStmt), r(R::YieldStmt)],
    RaiseStmtArg "raise_stmt_arg" AndIdent [r(R::Test), o(R::RaiseStmtFrom)],
    RaiseStmtFrom "raise_stmt_from" AndIdent [t(T::KwFrom), r(R::Test)],
    ImportStmt "import_stmt" Or [r(R::ImportName), r(R::ImportFrom)],
    ImportFrom2 "import_from_2" Or [r(R::DottedName), r(R::ImportFrom2b)],
    ImportFrom2b "import_from_2b" AndIdent [r(R::OneOrMorePeriodOrEllipsis), o(R::DottedName)],
    ImportFrom3 "import_from_3" Or [t(T::OpStar), r(R::ImportAsNamesParen), r(R::ImportAsNames)],
    ImportAsNamesParen "import_as_names_paren" AndIdent [t(T::DelParenOpen), r(R::ImportAsNames), t(T::DelParenClose)],
    OneOrMorePeriodOrEllipsis "one_or_more_period_or_ellipsis" OneOrMore [r(R::PeriodOrEllipsis)],
    PeriodOrEllipsis "period_or_ellipsis" Or [t(T::DelPeriod), t(T::Ellipsis)],
    ImportAsName "import_as_name" And [t(T::Name), o(R::AsName)],
    DottedAsName "dotted_as_name" AndIdent [r(R::DottedName), o(R::AsName)],
    AsName "as_name" AndIdent [t(T::KwAs), t(T::Name)],
    ImportAsNames "import_as_names" ListWithEnd [r(R::ImportAsName), t(T::DelComma)],
    DottedAsNames "dotted_as_names" List [r(R::DottedAsName), t(T::DelComma)],
    DottedName "dotted_name" List [t(T::Name), t(T::DelPeriod)],
    NameList "name_list" List [t(T::Name), t(T::DelComma)],
    AssertStmtExtra "assert_stmt_extra" AndIdent [t(T::DelComma), r(R::Test)],
    CompoundStmt "compound_stmt" Or [r(R::IfStmt), r(R::WhileStmt), r(R::ForStmt), r(R::TryStmt), r(R::WithStmt), r(R::Funcdef), r(R::Classdef), r(R::Decorated), r(R::AsyncStmt)],
    AsyncStmt2 "async_stmt_2" Or [r(R::Funcdef), r(R::WithStmt), r(R::ForStmt)],
    IfStmtElifList "if_stmt_elif_list" OneOrMore [r(R::IfStmtElif)],
    IfStmtElif "if_stmt_elif" And [t(T::KwElif), r(R::NamedexprTest), t(T::DelColon), r(R::Suite)],
    TryStmt2 "try_stmt_2" Or [r(R::TryStmtExceptAndMore), r(R::TryStmtFinally)],
    TryStmtExceptAndMore "try_stmt_except_and_more" AndIdent [r(R::TryStmtExceptList), o(R::ElseStmt), o(R::TryStmtFinally)],
    TryStmtExcept "try_stmt_except" And [t(T::KwExcept), o(R::TryStmtAsName), t(T::DelColon), r(R::Suite)],
    TryStmtAsName "try_stmt_as_name" AndIdent [r(R::Test), o(R::AsName)],
    TryStmtExceptList "try_stmt_except_list" OneOrMore [r(R::TryStmtExcept)],
    TryStmtFinally "try_stmt_finally" And [t(T::KwFinally), t(T::DelColon), r(R::Suite)],
    ElseStmt "else_stmt" AndIdent [t(T::KwElse), t(T::DelColon), r(R::Suite)],
    WithStmtList "with_stmt_list" List [r(R::WithItem), t(T::DelComma)],
    WithItem "with_item" AndIdent [r(R::Test), o(R::WithItemAs)],
    WithItemAs "with_item_as" AndIdent [t(T::KwAs), r(R::Expr)],
    Suite "suite" Or [r(R::SuiteBlock), r(R::SimpleStmt)],
    SuiteBlock "suite_block" AndIdent [t(T::Newline), t(T::Indent), r(R::SuiteBlockStmts), t(T::Dedent)],
    NamedexprTest2 "namedexpr_test_2" AndIdent [t(T::OpAssign), r(R::Test)],
    Test "test" Or [r(R::Lambdef), r(R::TestIfExpr)],
    TestIfElse "test_if_else" And [t(T::KwIf), r(R::OrTest), t(T::KwElse), r(R::Test)],
    TestNocond "test_nocond" Or [r(R::LambdefNocond), r(R::OrTest)],
    NotTest "not_test" Or [r(R::NotTest2), r(R::Comparison)],
    CompOp "comp_op" Or [t(T::OpLess), t(T::OpMore), t(T::OpDblEqual), t(T::OpLessEqual), t(T::OpMoreEqual), t(T::OpNotEqual), t(T::KwIn), r(R::CompOpNotIn), r(R::CompOpIs)],
    CompOpNotIn "comp_op_not_in" And [t(T::KwNot), t(T::KwIn)],
    CompOpIs "comp_op_is" And [t(T::KwIs), o(R::CompOpIsNot)],
    CompOpIsNot "comp_op_is_not" And [t(T::KwNot)],
    ShiftOp "shift_op" Or [t(T::OpDblLess), t(T::OpDblMore)],
    ArithOp "arith_op" Or [t(T::OpPlus), t(T::OpMinus)],
    TermOp "term_op" Or [t(T::OpStar), t(T::OpAt), t(T::OpSlash), t(T::OpPercent), t(T::OpDblSlash)],
    Factor "factor" Or [r(R::Factor2), r(R::Power)],
    FactorOp "factor_op" Or [t(T::OpPlus), t(T::OpMinus), t(T::OpTilde)],
    AtomExpr "atom_expr" Or [r(R::AtomExprAwait), r(R::AtomExprNormal)],
    AtomExprTrailers "atom_expr_trailers" OneOrMore [r(R::Trailer)],
    PowerDblStar "power_dbl_star" AndIdent [t(T::OpDblStar), r(R::Factor)],
    Atom "atom" Or [t(T::Name), t(T::Integer), t(T::FloatOrImag), t(T::String), t(T::Bytes), t(T::Ellipsis), t(T::KwNone), t(T::KwTrue), t(T::KwFalse), r(R::AtomParen), r(R::AtomBracket), r(R::AtomBrace)],
    Atom2b "atom_2b" Or [r(R::YieldExpr), r(R::TestlistComp)],
    TestlistComp "testlist_comp" AndIdent [r(R::TestlistComp2), o(R::TestlistComp3)],
    TestlistComp2 "testlist_comp_2" Or [r(R::StarExpr), r(R::NamedexprTest)],
    TestlistComp3 "testlist_comp_3" Or [r(R::CompFor), r(R::TestlistComp3b)],
    TestlistComp3b "testlist_comp_3b" AndIdent [t(T::DelComma), o(R::TestlistComp3c)],
    TestlistComp3c "testlist_comp_3c" ListWithEnd [r(R::TestlistComp2), t(T::DelComma)],
    Trailer "trailer" Or [r(R::TrailerParen), r(R::TrailerBracket), r(R::TrailerPeriod)],
    Subscript "subscript" Or [r(R::Subscript3), r(R::Subscript2)],
    Subscript3b "subscript_3b" Or [r(R::Subscript3c), r(R::Subscript3d)],
    Subscript3c "subscript_3c" And [t(T::DelColon), o(R::Test)],
    Subscript3d "subscript_3d" AndIdent [r(R::Test), o(R::Sliceop)],
    Sliceop "sliceop" And [t(T::DelColon), o(R::Test)],
    Exprlist "exprlist" ListWithEnd [r(R::Exprlist2), t(T::DelComma)],
    Exprlist2 "exprlist_2" Or [r(R::StarExpr), r(R::Expr)],
    Dictorsetmaker "dictorsetmaker" AndIdent [r(R::DictorsetmakerItem), o(R::DictorsetmakerTail)],
    DictorsetmakerTail "dictorsetmaker_tail" Or [r(R::CompFor), r(R::DictorsetmakerList)],
    DictorsetmakerList "dictorsetmaker_list" And [t(T::DelComma), o(R::DictorsetmakerList2)],
    DictorsetmakerList2 "dictorsetmaker_list2" ListWithEnd [r(R::DictorsetmakerItem), t(T::DelComma)],
    Classdef2 "classdef_2" AndIdent [t(T::DelParenOpen), o(R::Arglist), t(T::DelParenClose)],
    Arglist "arglist" ListWithEnd [r(R::Arglist2), t(T::DelComma)],
    Arglist2 "arglist_2" Or [r(R::ArglistStar), r(R::ArglistDblStar), r(R::Argument)],
    ArglistStar "arglist_star" And [t(T::OpStar), r(R::Test)],
    ArglistDblStar "arglist_dbl_star" And [t(T::OpDblStar), r(R::Test)],
    Argument "argument" AndIdent [r(R::Test), o(R::Argument2)],
    Argument2 "argument_2" Or [r(R::CompFor), r(R::GenericEqualTest), r(R::Argument3)],
    Argument3 "argument_3" And [t(T::OpAssign), r(R::Test)],
    CompIter "comp_iter" Or [r(R::CompFor), r(R::CompIf)],
    CompFor "comp_for" AndBlank [t(T::KwFor), r(R::Exprlist), t(T::KwIn), r(R::OrTest), o(R::CompIter)],
    CompIf "comp_if" And [t(T::KwIf), r(R::TestNocond), o(R::CompIter)],
    YieldArg "yield_arg" Or [r(R::YieldArgFrom), r(R::Testlist)],
    YieldArgFrom "yield_arg_from" And [t(T::KwFrom), r(R::Test)],
}

const _: () = assert!(Rule::ALL.len() <= 256);
