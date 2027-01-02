# How `zeniba-py` is built

The rules that every part of the VM relies on. The [port plan](../../../docs/rust-port-plan.md#the-python-vm) says why. Change this page in the same pull request as the code.

## Memory comes from the caller

The crate is `no_std`, has no `unsafe` and uses no `alloc`. The owner of a VM lends it three slices for its whole life: the **arena** (`&mut [u32]`, PSRAM on the badge), the **value stack** (`&mut [Value]`) and the **frame table** (`&mut [Frame]`), both SRAM on the badge. Ending a process means: release its handles, drop the VM, reuse the slices.

## Values

A `Value` is one `u32` on every target, also on a 64-bit computer.

| Low bits | Meaning |
| --- | --- |
| `...1` | Small integer, 31 bits, signed |
| `..00` | Reference: word offset of a block in the arena, shifted left by 2. Offset 0 is never a block, so the word 0 is `NULL`: an unset local, an empty slot |
| `..10` | Immediate: 3 more bits for the class, then a 27-bit index. The classes are constants (`None`, `False`, `True`, `Ellipsis`, `NotImplemented`, the empty tuple), static names, and static objects such as built-in types and functions, and modules with their functions |

`NULL` never reaches Python code. Floats are 32-bit and live in a block. Identity (`is`) is equality of the word, except where MicroPython's rules say otherwise.

## Blocks

Every block starts with two header words.

| Word | Contents |
| --- | --- |
| 0 | Size in words including the header (21 bits), kind (7 bits), colour (2 bits), two flags for the kind's own use |
| 1 | Link. The collector's list of blocks to scan while it runs, the free list's next block in a free block, 0 otherwise |

An arena therefore holds at most 2^21 words, 8 MB, and at least 1024 words.

The one exception to the two header words is a gap of one word, left when a split or a shrink has a single word over. It is a free block with word 0 only, on no list, until a sweep merges it. So a block is always exactly as large as was asked for, and a tuple's length is its payload's.

The arena starts with two tables: the heads of the free lists, and a bitmap with one bit for each word of the arena, set where a block starts. No block is at offset 0 because the tables are there. Every use of a reference checks that it is in range, that a block starts there and that the block is not free. A header alone could not tell, because payload words can look like one. The bitmap costs a 32nd of the arena.

A block's payload starts with a fixed number of raw words that depends on its kind. The rest is `Value`s, or raw bytes for a kind without references. One table gives this for each kind, and the collector uses nothing else. `str` and `bytes` blocks keep their exact length in bytes in their first raw word. A growing object (list, dict, bytearray) is a small fixed block that refers to a payload block, so its identity stays when it grows.

A large block is not zeroed or copied in one piece. A raw block (`alloc_uninit`) or a `str` or `bytes` block (`alloc_bytes_uninit`) is taken unzeroed and written in pieces. What it held before can come from an earlier process, so it is written in full before Python sees it. A large `Values` or `Tuple` block is taken as kind `FILLING`, whose last payload word counts the values written so far. The collector scans only those, so what the block already holds stays alive while the rest is made. The last value takes the counter's place and the block gets its kind.

Safe code cannot borrow two payloads at once, so the heap itself copies values or bytes between blocks, or within one.

**One exception: a list that grows.** `list.append` zeroes a block twice as large and copies the items in one step, three words of work for each item, which are charged as fuel. In the largest arena, 8 MB, a list grows to at most 2^20 items. Its last growth writes 1.5 million words. Slicing this can come later.

**Known gap: unpacking.** `a, *b = sequence` copies the rest into a new list in one step, and `UNPACK_SEQUENCE` pushes its items in one step. The work is charged as fuel. A very large list makes that step long.

## Allocation never collects

This is the most important rule. `alloc` either returns a block or fails with `Fault::NoSpace`. It never starts a collection, so Rust code may hold `Value`s in local variables without registering them.

- **Allocate first, change afterwards.** An operation makes all its allocations before its first visible change. If it returns `NoSpace`, nothing that Python can see has happened, apart from garbage.
- **The VM collects and repeats.** On `NoSpace` the dispatch loop keeps the instruction pointer and the operands, runs a full collection, and runs the same step again. If it fails again, the VM raises `MemoryError`. That exception is made when the program starts, so raising it needs no memory.
- **All live values are in known places** between two steps: the value stack, the frames, the VM's own named registers, and what they reach.

Free blocks lie in lists by size class (two levels, as in TLSF), so an allocation takes a bounded time. The price is that it can miss a block that would fit: in the class of the request itself it looks at the first block only. So only a block less than about 6 % larger than the request can be missed. The sweep merges neighbours and rebuilds the lists. An operation may free a payload block that only it can know, such as the old storage of a list that grew, or give back the end of a block. Neither merges: the lists are singly linked, and the collection that follows a failed allocation merges everything.

## Collection

Mark and sweep, without moving anything. The process does not run between the start and the end of a collection, so no write barrier is needed, but the collector is a state machine and can pause: `gc_step(fuel)` returns "more" or "done". The list of blocks to scan runs through the link words and needs no memory and no recursion. A large block is scanned in pieces. The time is linear in the size of the arena. Allocating, freeing, filling a block or changing its values during a collection is `Corrupt`. The raw words stay writable, which is how the table of names drops its entries. A collection pauses once between marking and sweeping, so that weak references can be dropped.

Two things are weak. The table of interned names drops names that nothing refers to. A block that stands for a system object (a handle) is reported to the host when it dies, so that a forgotten file or socket is closed.

## Steps and fuel

There is no clock in this crate. The caller gives the VM **fuel**. Each instruction costs 1, and work inside an operation costs 1 for about every 16 words or 64 bytes it touches. `Vm::run(fuel)` returns when the fuel is used up, when the process waits for a result from Rust, or when the program ends. The board chooses the amount so that a run takes at most 5 ms.

`STEP_FUEL` is 256 fuel, which is 4,096 words or 16 KiB touched, the same as `text::TEXT_STEP`. A pass inside one step that stays below it for the largest input that the limits allow only needs its charge.

- An operation whose size depends on data and may cost more than `STEP_FUEL` does not loop to the end. It gets a frame of its own, keeps its position there, and does one piece per step.
- No Rust function of the crate calls the dispatch loop. A built-in that has to call Python returns "call this" from its step and gets the result in its next step.
- No recursion in Rust over data that Python can nest. Printing, comparing, hashing, parsing and freeing nested objects keep an explicit stack in a frame, or have a fixed depth limit that raises an error.

## Errors

A step returns `Result<_, Fault>`. `Fault` is `NoSpace`, or `Raise` with the exception object already stored in the VM, or `Corrupt` for a broken invariant such as bad bytecode. `Corrupt` ends the process and not the badge. Nothing panics. Offsets read from the arena, from bytecode and from files are checked at each use.

## Names

A name is a static name (an immediate) or a block of kind `STR` with the flag "interned". Interning looks in the static table first and then in the arena's table, so equal names are always the same `Value`, and comparing names is one comparison. Text that is not UTF-8 is refused.

Names whose hashes are equal make loading quadratic in their number, which the arena limits.

The static names are declared once, in `names/mod.rs`, and are found by binary search in an order made at compile time. The first ones have MicroPython's numbers, because `.mpy` files refer to them by number, and a compile-time check guards their number and order. Our own names follow them.

The arena's table is a raw block, so the collector does not trace it. At `Marked` the owner calls `Names::sweep_step` until it is done, which drops the names that nothing refers to. Growing the table is one step, in proportion to the number of names.

`str` values are static names or `STR` blocks. `string::str_bytes` gives the bytes of either. All strings and `bytes` have one hash: MicroPython's djb2, kept at 30 bits where MicroPython keeps 16, so that large dictionaries do not fill up with collisions. `hash()` of a string therefore gives other numbers than MicroPython's.

## Dictionaries

Python dictionaries, module globals, instances and keyword arguments share one storage (`dict`). A fixed block refers to a block of entries (key, value and hash, in the order of insertion) and, above 8 entries, to an index block, a hash table of entry numbers. Removing a key leaves a hole. A full block of entries is rebuilt into new ones, which drops the holes. Replacing a value never rebuilds.

**Growing goes in steps.** The new blocks and the position live in the dictionary block, so a collection may run between two steps. Both blocks are allocated before anything else changes. Anything else that changes the dictionary, or searches it for a Python key, completes the rebuild first in one long step (`clear` drops it instead). That is the price for an entry number that stays valid. Completing it writes up to a few million words for the largest dictionary. It stays one step: `rebuild_cost` says how much, and the VM takes that from the fuel before it asks for it, so the run that follows is short of fuel instead of the step being sliced. `store_cost` and `delete_cost` say which of the two a call is, one piece or the rest of a rebuild. A store of Python through `set`, as `setdefault`, `update`, `fromkeys` and the operations of sets make, finishes a rebuild in its step, and `set_cost` charges all of it. A set display (`BUILD_SET`) stores its operands with `set` too. Their number is bounded by the value stack, and it charges one unit for each.

| Caller | Use |
| --- | --- |
| A store that a program can repeat without bound, with a key that needs no Python code (globals, attributes, items with such keys) | `set_step` until it returns `true`, one call per step |
| A store whose key needs `__eq__` | `Search`, then `set_value` in the same step, or `insert_new`. If that returns `false`: `reserve_step` until `true`, no search in between, then search again |
| Rust filling a dictionary to a known, small size (keyword arguments, module set-up) | `set` |
| Look-up by name | `get` |

**Keys that need Python.** `direct_hash` and `direct_equal` cover small integers, booleans, `None` and the other immediates, names, `str` and `bytes`. Floats and large integers are covered too. A tuple, a `frozenset` and an instance whose class or built-in base says how it compares are hashed and compared by frames. For other keys the caller supplies the hash, and `Search` answers `Found`, `Absent`, `Compare(entry)`, `More` or `Changed`. It keeps its state in five slots of a frame. If an `__eq__` changes the keys, the search begins again, at most 8 times, and then says `Changed`, for which the VM raises `RuntimeError`. `get`, `set_step` and `delete` take such stored keys as different from theirs. So a dictionary that holds such a key needs `Search` also for a simple key with its hash. `dict::asks` says whether it does, and `ops::takes_frame` asks it for every key that a program gives.

**Iteration** is by position in the entries. A change between two calls can make it skip or repeat keys, as in MicroPython, but it cannot fail. It ends, unless the program keeps adding keys until memory runs out.

## The lexer

The compiler starts with `compile::lexer`, which gives MicroPython's tokens.

**Interface.** `new_lexer(heap, source)` takes a `str` or `bytes` block and returns one `Value`, the lexer. `next_token(heap, lexer, fuel)` returns a token, or `None` when the fuel is used up. A token has a `TokenKind`, its line and column from 1, and a range of a block. `text` reads that range and `copy_text` copies it into a new block. The range is the source itself where the bytes are the same, and a buffer of the lexer else. It is valid until the next call. The kinds are in MicroPython's order, so the binary operators of one group follow each other.

- Names, numbers, `str` and `bytes` have a text. A number has no underscores and is not checked: `int::parse` with base 0 reads an integer, `float::parse` the rest.
- The bytes of a `str` are not checked for UTF-8. The parser refuses one that is not, also from a `\ud800` escape.
- Names of more than 255 bytes are for the parser to refuse.
- Errors are tokens: `Invalid`, `DedentMismatch`, `LonelyStringOpen`, `MalformedFString`, `IndentTooDeep`, `BracketsTooDeep` and `UnicodeName`. The parser stops at the first one.

**Steps.** A step takes one character or a few. 32 steps cost 1 fuel, and a call costs at least 1. All state is in the lexer block, so a collection may run between two calls. After `NoSpace` the same call can be repeated.

**Limits.** At most 100 levels of indentation and 200 open brackets, as in CPython. Each f-string inside the expression of another one opens two brackets, so about 100 levels of f-strings fit, fewer inside other brackets. A token's text is copied into the lexer's buffer in one piece, so a very long one is charged too little fuel, and the buffer stays until the lexer is dropped. Many f-strings inside the expression of one f-string cost quadratic time, as in MicroPython, and the host can stop it.

`__debug__` is always `True`.

**F-strings** are rewritten as MicroPython does it. The string keeps its braces, formats and `!r`, without the expressions. After the last of the adjacent strings the lexer reads `.format((expression),...)` from a block of its own, and then the rest of the source. An f-string in such an expression is rewritten in the same way, each level taking a shorter text than the one around it. `{a=}` writes `a=` into the string. The expression ends at the first `}`, `:` or `!r` outside `[` and `{`, also inside quotes.

**Differences from MicroPython.**

- Newlines in the expression of an f-string are counted once. MicroPython counts them again when it reads the expression, so later line numbers are too large there.
- A backslash in front of a character that is not ASCII, in a raw `str` or as an unknown escape of a `str`, keeps the bytes of the source. MicroPython encodes the first byte as a character of its own, which garbles the text. In `bytes` it keeps the byte, as here.
- The limits of indentation and brackets above. MicroPython has none.
- `\N{...}` is a token. MicroPython raises `NotImplementedError` from the lexer, so the parser does that here.

## The parser

`compile::parser` follows MicroPython's `parse.c`: its grammar table, its rule stack and the stack of results, none of which recurses.

**Interface.** `new_parser(heap, source, input)` returns one `Value`, the parser. `parse_step(heap, names, parser, fuel)` returns `More`, `Done(root)` or `Failed { error, line }`. `ParseError` gives the exception class and, with `Display`, the message. The caller keeps the parser, and with it the tree, alive.

**Steps.** A step matches one token or rule, makes one leaf or makes one node. All state is in the parser block and what it refers to. After `NoSpace` the same call can be repeated. The stacks double when they fill. A long list is copied into its node and into a larger stack in one step, like the growth of a list.

**Depth.** The rule stack holds at most 8192 rules. Each `(` or `[` leaves 16 rules on it, so the 200 brackets of the lexer fit. Beyond it the error is `RuntimeError: maximum recursion depth exceeded`. No branch of the tree is deeper than this.

**The tree** has MicroPython's shape, with its rule numbers (`compile::Rule`). `compile::node` reads it. A child is one `Value`:

| Value | Node |
| --- | --- |
| `NULL` | no node |
| small integer | an integer literal |
| static name or interned `str` block | an identifier |
| an immediate that is no Python value | a token, such as `None` or `+` |
| `Values` block | a branch: first a small integer with the line above the rule, then the children |

A branch of the rule `ConstObject` has one child, which is the object of a literal: a `str`, `bytes`, a large `int` or a name. A name there stands for the `str` of that text, where MicroPython has a string leaf. A `str` of up to 10 bytes becomes a name, a longer one only if it is a static name. MicroPython also uses a name for a longer `str` if the text happens to be one already. Lines beyond 4,194,303 count as that line.

**Memory.** A branch with `n` children takes `n + 3` words, so 12 bytes plus 4 for each child. A guess for ordinary code, not measured, is 3 to 4 branches of about 2 children for each line, which is about 80 bytes for each line and 80 KB for a module of 1,000 lines, plus names and literals. The source and the two stacks come on top. Nothing frees the tree but dropping the parser.

**Folding** is MicroPython's: `and`, `or` and `not` of constants, integer and float arithmetic, tuples of constants, `name = const(value)` and statements that are only a constant, such as docstrings, which become `pass`. An integer result of more than 4,096 bits is left for the program to compute, and so is an integer operation on such an operand, except that `/` and a negative power are folded through floats, as MicroPython does. So `X = const(1 << 5000)` is `SyntaxError: not a constant`. An operation that raises, such as a division by zero, stays in the tree. The constants of modules, such as `errno.ENOENT`, are not folded.

**`async` and `await`** are `SyntaxError: async and await are not supported`.

**Numbers.** `float::parse` reads a float literal. A complex literal is `SyntaxError: complex values not supported`, because the VM has no `complex`.

**Differences from MicroPython.**

- The depth limit above. MicroPython's parser has none.
- No complex literals. `1ej`, `1e+j` and `.5ej` are `invalid syntax for number`, where MicroPython says that complex values are not supported.
- A `str` or name that is not UTF-8, also from `\ud800`, is `SyntaxError: invalid syntax`.
- After a broken expression in an f-string, such as `f'''{x))\n}'''`, the error can be an `IndentationError` where MicroPython says `invalid syntax`.

## The compiler

`compile::codegen` turns the tree into an `.mpy` image with the bytecode that `mpy-cross` makes. It follows `py/compile.c`, `py/scope.c` and `py/emitbc.c` pass by pass: the same scopes, the same instructions, the same order of names and constants, the same line table and the same frame sizes. So far it does the module scope with statement lists, `pass`, `if`, `while`, `for`, `break`, `continue`, `global`, `nonlocal`, `del`, expression statements, `try`, `with`, `raise`, `assert`, every form of assignment and of `import`, all expressions, `yield` as a statement, the scopes of `def`, `class`, `lambda`, comprehensions and generator expressions, decorators and `return`: all statements but those with `async` and `await`, which the parser refuses. t-strings are not part of this: MicroPython has them from `FULL_FEATURES`, and the badge is built with `EXTRA_FEATURES`.

**The driver.** It does not recurse. The work is a stack of tasks in the arena, and a task is a call that is still to be made: its kind, one value (usually a node) and two numbers. A rule of the grammar is a function that appends tasks in the order in which `compile.c` makes the calls. The driver turns what a task appended around, so that the first runs next. `compile_if_stmt` reads

```rust
self.push(heap, Task::Cond, condition, 0, fail)?;   // c_if_cond(comp, pns->nodes[0], false, l_fail);
self.push(heap, Task::Node, block, 0, 0)?;          // compile_node(comp, pns->nodes[1]);
self.push(heap, Task::Jump, Value::NULL, end, 0)?;  // EMIT_ARG(jump, l_end);
self.push(heap, Task::Place, Value::NULL, fail, 0)?; // EMIT_ARG(label_assign, l_fail);
```

What `compile.c` does in a loop over a list is a task that handles one item and appends itself for the rest (`Children`, `Elif`, `CondEach`). `Children` is `compile_generic_all_nodes`, which gives an error the line of the child, and `Elements` is a loop that does not. State that a rule changes halfway, such as the depth of the handlers, is changed by a task at that place. Labels are only numbers inside the compiler, so a rule takes them when it is expanded. The passes, the walks to outer scopes and the writing of the image are tasks too. There can be 65,536 tasks at once, beyond which it is `RuntimeError: maximum recursion depth exceeded`.

**Steps.** `compile_step` takes fuel, one for each task and more for long copies and searches. All state is one block and what it refers to, so a collection may run between two calls and a program can be stopped between any two. A task only appends above itself and is taken off after nothing can fail any more. Its other changes to the arena come out the same when it runs again: names and constants are found before they are added, the rest is maximum, or the same bytes at the same place. So after `NoSpace`, or while a dictionary is being rebuilt, the same task runs again. Blocks that grow are behind a holder, so that the state that is taken back never names a freed block. A constant is found by a hash of a bounded part of it: the length and both ends of a text, the length of a tuple and its items level by level, 32 values in all. Constants that share a hash are compared a piece in a step, with the position kept beside the table. The hash is taken again in each of these steps and is charged, but does not count against the piece, so that every step compares something. The fuel grows with what is compared, also for constants made to collide. A step that ends in an error or in `NoSpace` is charged too.

**Functions.** `def` and `lambda` share the tasks for defaults and parameters, which differ only in the rules of the tree. Annotations are not compiled, as in MicroPython, so their names do not even get a number. A decorator of `micropython` is not a value: `@micropython.bytecode` is dropped.

**Loops.** `break` and `continue` need the labels of the loop around them and whether it has an iterator to drop. That is state of the compiler, which a task changes before and after the body, so `else` has the loop outside. A `for` over `range()` with one to three plain arguments and a small integer as step counts on the stack, as in `compile.c`.

**Class and import.** A class is a scope like a function, built by a call of `__build_class__`. The name of `import a.b.c` is one string that the compiler puts together, so it is limited to 255 bytes, like other names. The dots of a `from` import are counted a part in each task.

**Blocks.** `try` and `with` count how deep they are nested, for the frame size and for `break` and `continue`, which leave as many blocks as are between them and their loop. An `except` block and an item of `with` take a task each. A program that `Input::Single` reads prints the values of the expression statements of its module scope through `__repl_print__`. `mpy-cross` has no such mode, so a test compares it with a file that calls `__repl_print__`. The built-in function `__repl_print__` writes the `repr` of a value that is not `None` and keeps the value for the name `_`.

**Walks over names and targets.** The numbers of the locals, the cells that end a prelude and what a function closes over take up to 64 names in a task, and fewer long ones, since each name is hashed and a task stops at about 128 fuel of that. What a dictionary reads, its places past the first few and the keys that it compares, it counts, and the compiler and the parser charge that after each step, so it holds for every look-up of theirs. A walk that stops by its work looks at the same count. The search for a starred target takes 256. The `*x` parameter is put in its place from the counts of parameters, the first parameter of `super()` is the first name, and the defaults are counted as they are compiled, so none of these three walks. The arguments of a call are counted as they are compiled too.

**While the program runs** (`vm/dynamic.rs`). `compile`, `eval` and `exec` are native frames that parse, compile and load in steps, and then call the code as a function. The state of the three is one block. A `str` or `bytes` source is read where it is; a `bytearray` or a `memoryview` is copied first, a piece in a step, since Python code can change it. No call of `Vm::interrupt` starts between the pieces of the copy. `__repl_print__` writes 256 bytes in a step. `next_source` collects in one go if the source finds no room, and keeps what the last program raised, and its report, until the source is accepted. Without room for it, they go before the collection once `print_exception` has said that all is written, so an exception that holds most of the arena does not stop a host that prints its reports. When the program ends, a class that `Vm::raise` asked for and that was not taken is dropped, and so are a call of `Vm::interrupt` that has not started and, if the program ends with an exception of its own, one that left such a call. An error of the source is raised with its file, its line and, from the compiler, its block in the traceback. The code gets the namespaces that `builtinevex.c` gives it: without a dictionary, the globals of the function that calls, and as locals those of the nearest module or class body below it, so the locals of a function are not seen. A code object holds its code block, and each run sets the globals of its module. `Vm::start_source` starts from a source, `Vm::next_source` takes the next one of a program that has ended, with its globals, and `compile::continue_with_input` says whether a REPL has to ask for another line. `_` is a value of the VM that the name falls back to, where MicroPython writes it into `builtins`. `execfile` reads a file as `import` does and runs it in the namespaces of `eval`.

**A file that changes while it is read.** The VM asks for the size once and then for one piece after the other, and a path does not say which file it means. A file replaced by another of the same size would be compiled as a mixture, and one that grew would be cut off at its old size. So `stat` gives a mark of the file with its size, the frame keeps it, and each `read` gives it back. The host compares it with the file as it is and answers `Failed`, and the program gets an `OSError`. `zeniba-host` mixes the mark from the inode, the size and the times of change. The 30 bits are a fingerprint, so two contents can have the same mark and hide a change.

**Comparison with `mpy-cross`.** A test compiles a list of sources with both and compares the images byte by byte, and for errors the whole line of the traceback with the block, the class and the text. The comparison is skipped where `MICROPY_MPYCROSS` is not set.

**Settings of `mpy-cross`.** It builds at MicroPython's default level with its own `mpconfigport.h`, and that decides what is optimised: two and three values are swapped without a tuple, and the special case for `OrderedDict` in a dictionary display is off, since its level is below the one that turns it on and it has no `collections`.

**Scopes** (`scope.rs`) are blocks in a list, the module first. An expression that makes a scope adds it to the list in its scope pass and writes its index into a child of its node that the parser left blank, as `compile.c` does. A scope keeps its names in a dictionary, which gives the order of the locals and a lookup that does not search all of them. Looking for a name in outer scopes takes one task for each scope. The `*x` parameter comes after the keyword-only ones, as in MicroPython, by exchanging two places when the names are read.

**Memory.** Not measured. For a module of 1,000 lines the tree is about 80 KB. The tables of names and constants and the scopes are guessed at 10 to 30 KB, the labels at a few KB, the work stack at a few KB, and the code and the image at about 10 KB each. The image grows by doubling, so for a moment it takes up to three times its size. Once the code of all scopes is written, the compiler drops its references to the tree and the labels before it writes the image, so the tree goes if the parser is dropped too.

**Errors** are `CompileError`, with MicroPython's class and text, the line and the name of the module or function. The line is that of the node where the error is, else of the nearest statement of a list around it, else of the tree of the scope.

**Differences from MicroPython.**

- A float constant is written with the shortest digits of the `f32`. `mpy-cross` computes in `f64` and writes more digits, and it can fold to another value.
- A `str` of more than 10 bytes is a constant unless it is a static name of the VM, which includes the names of built-ins such as `UnicodeError` and `__globals__`. MicroPython makes it a name when it has seen it as one already. So a long `str` can be a name in one image and a constant in the other, in both directions.
- The constants of modules are not folded, see the parser.
- A `str` that `const()` named and that the image holds as a name (up to 10 bytes, or a static name of any length) is loaded like one written in place, not as a constant object. The tree does not tell the two apart. An error at such a use has another line too, since `mpy-cross` gives a constant object the line of the use (`parse.c:609`) and a short `str` none.
- A constant tuple that nests more than 31 deep, and functions that nest more than 32 deep, are refused, as the loader would refuse them.
- A function with more than 65,535 locals and stack slots is `RuntimeError: function too large`, and a file name of more than 255 bytes `RuntimeError: name too long`. Neither would load.
- The limit of the work stack above.
- An error names the line of the faulty node. Where that has none, it is the line of the nearest item with a line of a list around it, such as a statement of a block or an item of a list display, else that of the tree of the scope. This can be the line of the `def`, of the first decorator, or of the `if` before an `elif`. MicroPython starts from the same place, but `compile_error_set_line` writes only while the line is still 0, so where the faulty node has none and `compile.c` goes on, a list that it compiles later sets it. `mpy-cross` then names another line, which can be further down or further up than the fault.
- There is no native code. `@micropython.native`, `viper`, `asm_thumb` and the other assemblers are `SyntaxError: invalid micropython decorator`, as in a MicroPython without them. `mpy-cross` without `-march` says `invalid arch`, and the badge's MicroPython compiles them.
- A call with more than 255 positional or 255 keyword arguments is `SyntaxError: too many args`, and more than 255 targets before or after a `*x` are `SyntaxError: too many targets around *x`. The instructions have 8 bits for each count, and `mpy-cross` writes bytes that mean something else.
- More than 255 variables closed over by one function, or a cell whose local number is above 255, is `RuntimeError: too many closed-over variables`. `mpy-cross` asserts or cuts the byte.
- A jump that would leave more than 127 handlers is `RuntimeError: maximum recursion depth exceeded`, for the same reason.

## Programs

Code always arrives as an image in the `.mpy` format, version 6, in one `bytes` block of the arena. The compiler writes the same format into such a block, so there is one loader, and stock MicroPython can check what our compiler makes. A file with native code is refused. The loader checks an image completely and once: every length and offset, every opcode, every table index and local number, that each jump and handler leads to the start of an instruction of the same function, and that no function can run off its end. It does not prove the depth of the operand stack or of the handler stack, so the VM checks both as it runs. It works in steps and does not recurse. After it, the dispatch loop still uses checked reads, but a failed one is `Corrupt`.

A **code** block refers to its image and holds offsets into it. Bytecode is not copied. All code blocks of a module refer to one **module context** block, which holds the image, the name table, the constants and the globals. The opcodes and the one decoder of instructions are in `opcode.rs`.

The loader keeps all its state in one block, so a collection may run between two of its steps. Tuples in tuples and functions in functions go onto a stack of its own, 32 deep at most: functions may nest 32 deep, tuples 31. Names have at most 255 bytes, as in MicroPython. Float constants are made, from a text of at most 64 bytes, where MicroPython takes any length. Complex constants are refused. An integer constant of any size is made, a long one in steps of its own (`int`). Each refusal has a reason (`LoadError`), which Python will see as a `ValueError`. The check of the jumps of a function takes one bit of memory for each byte of its bytecode and time in proportion to its length.

## What the loader leaves to the VM

The loader checks what one instruction shows by itself. The VM checks the rest as it runs. Where nothing else is said, a failed check is `Corrupt`. This is the whole list; a change to the loader or the VM keeps it whole.

- **Operand depth.** No instruction reads below the first operand slot of its frame or writes behind the `n_state` slots. This holds for every count (`BUILD_*`, `UNPACK_*`, calls, `MAKE_CLOSURE`), for the depth in `STORE_COMP`, for the iterator slots of `GET_ITER_STACK` and `FOR_ITER`, and for the iterator that `UNWIND_JUMP` drops.
- **Handler depth.** `SETUP_*` stays within `n_exc_stack`. `POP_EXCEPT_JUMP`, `END_FINALLY`, `WITH_CLEANUP` and `UNWIND_JUMP` never leave more handlers than are active. Entering a handler, or leaving a running `finally` handler by a jump or a return, cuts the operand stack back to the depth of that handler. A stack that is already lower is `Corrupt`.
- **`NULL` and markers.** Neither is a Python value. A marker stands on the operand stack for a pending jump or return (below). Every operand of every instruction refuses both, except these:
  - `POP_TOP`, `ROT_TWO`, `ROT_THREE`, `DUP_TOP` and `DUP_TOP_TWO` move, copy or drop any slot.
  - `STORE_SUBSCR` and `STORE_ATTR` accept `NULL` as the value. It means delete.
  - `CALL_METHOD*` and `WITH_CLEANUP` accept `NULL` in the self slot of a method pair.
  - `CALL_FUNCTION_VAR_KW` and `CALL_METHOD_VAR_KW` accept `NULL` as the key of a keyword pair. Its value is then a `**` argument.
  - `MAKE_FUNCTION_DEFARGS` and `MAKE_CLOSURE_DEFARGS` accept `NULL` for the default tuple and for the dictionary.
  - `FOR_ITER` accepts `NULL` in its iterator slots (below).
  - `END_FINALLY` and `WITH_CLEANUP` accept markers (below).
  - The exception match of `BINARY_OP` accepts a marker on the left and gives `False`.
- **Unset names.** A local or a cell can be empty (`NULL`). Loading or deleting it then raises `NameError`.
- **Cells.** `LOAD_DEREF`, `STORE_DEREF` and `DELETE_DEREF` check that the local holds a cell.
- **Generators.** `YIELD_VALUE` in a frame that is no generator's is `Corrupt`. A `YIELD_FROM` there completes if the delegate has ended, and is `Corrupt` if it has an item to pass on. It is also `Corrupt` when the operand below the value is no iterator and no generator.
- **Iterator slots.** `FOR_ITER` reads four slots. If the first is `NULL`, the second holds an iterator object, and `FOR_ITER` checks that it is one. `GET_ITER_STACK` can leave this form, and a generator expression builds it with `LOAD_NULL`. Any other first slot means an iterator that `GET_ITER_STACK` laid out in the slots themselves. These slots hold ordinary values only, never a raw offset or address, and every step checks their types and ranges again. Bytecode that fills the slots by hand can get a wrong iteration or `Corrupt`, but it cannot break a memory rule.
- **Counts in instructions.** The closed-over values of `MAKE_CLOSURE` are among the operands and are no more than the positional parameters of the child. The handlers that the extra byte of `UNWIND_JUMP` counts are active.
- **Defaults.** When a function is made, the default tuple has exactly `n_def_pos_args` values of the child, and is `NULL` when that is 0. The dictionary of keyword defaults is there exactly when the child has `DEFKWARGS`, else `NULL`. This also holds for `MAKE_FUNCTION` and `MAKE_CLOSURE`, which pass neither.
- **Operand types that MicroPython assumes.** The target of `STORE_COMP` is a list, dictionary or set as its argument says. The target of `STORE_MAP` is a dictionary. The bitmap of a `*_VAR_KW` call is a small integer. `END_FINALLY` and `WITH_CLEANUP` get `None`, an exception or a marker.
- **Errors of the program.** A key of a keyword argument that is not a `str`, and a class operand of `LOAD_SUPER_METHOD` that is not a class, raise `TypeError`. So does an operand of `IMPORT_STAR` that is neither a module nor an object with a `__dict__`, or whose `__dict__` is not a dictionary.
- **Pending jumps and returns.** A `finally` body, and the `__exit__` or `__aexit__` call of a `with`, can run on behalf of a jump or a return, which goes on afterwards.
  - Each handler keeps its kind: `except`, or `finally`, which `with` also uses. It is running when the current instruction starts at or after its target.
  - `UNWIND_JUMP` and `RETURN_VALUE` leave handlers from the innermost one. They drop an `except` handler and a running `finally` handler. A `finally` handler that is not running is run first.
  - MicroPython keeps the destination on the operand stack, where bytecode could push any number and jump into an instruction. Here the destination and the number of handlers still to leave, or the return value, are kept in the slots of the handler that runs. No instruction can read or write them.
  - The operand stack gets two markers without data, because MicroPython leaves two operands there and `async with` rotates them.
  - `END_FINALLY` with a marker on top consumes two markers and takes the data from the innermost handler, which it closes. `WITH_CLEANUP` with a marker on top expects a second one below it and leaves both for `END_FINALLY`. A single marker, or a handler without data, is `Corrupt`.
  - Leaving a handler drops its data. So a jump or a return out of a running `finally` body replaces the one that was pending.
  - The slots are there: `compile.c` counts a level from `SETUP_*` to the `END_FINALLY` that closes it, so `n_exc_stack` includes the handler while its body runs, and a `try` inside that body counts one more. The destination of `UNWIND_JUMP` itself is a jump that the loader has checked.

## Frames

The frame table holds one small record for each active call, and the value stack holds everything a frame refers to. There are two kinds of frame.

- A **Python frame**: the function, the instruction offset, and a region of the value stack. The region has the `n_state` slots of the prelude, with locals and operands where MicroPython has them, followed by five slots for each exception handler: target, operand depth with the kind of handler, saved exception, and two for a pending jump or return.
- A **native frame**: an operation of ours that calls Python, waits, or takes many steps. It has the static object of the operation, a small step counter and a region with as many slots as the operation asks for, the arguments first. All its state is in there. The operations are a table of `Stepped` entries (`vm/stepped.rs`), and `vm/native.rs` runs them.

A popped or finished slot is set to `NULL`, so the collector can take the whole stack up to its top as roots.

The depth of calls ends at the size of the frame table or of the value stack, whichever is reached first. Both raise `RuntimeError("maximum recursion depth exceeded")`.

## Calls

A function is a block with its code block, the tuple of positional defaults and the dictionary of keyword defaults. A closure is a block with a function and the values it closes over, which the call puts in front of the other arguments.

A call of a function first lays out its arguments on the value stack, above the region of the new frame: positional ones with the `*` arguments taken apart, then pairs of name and value with the `**` arguments taken apart. From there they go into the locals by the rules of `mp_setup_code_state`. The operands of the caller stay until nothing can fail, so the instruction can run again.

A built-in function gets its arguments from the same place and pushes its result at once. The built-in names are a table that `LOAD_NAME` and `LOAD_GLOBAL` read after the globals.

## One step

An instruction and a step of a native frame have the same form. They get an optional **resume** value: nothing the first time, then the outcome of the call or wait they asked for. They end in one of these ways:

| Outcome | Meaning |
| --- | --- |
| `Next(value)` | Finished. A Python frame pushes the value, a native frame returns it to the frame below |
| `Exhausted(value)` | An iterator has ended. For Python code this is `StopIteration(value)`, but no exception object is made unless somebody catches it |
| `Call(function, arguments)` | Call this and give me the outcome as resume |
| `Wait(operation)` | Pause the process until the host delivers a result for this operation |
| `Item` | Give me the next item of the iterable in my first slot |
| `Resume(sent)` | Resume the generator in my first slot with this value or exception |
| `More` | Not finished, step me again. Used by long work |
| `Operator(operation, operands)` | For a native frame: do this operator and give me the result |
| `Fault` | `NoSpace` repeats the same step after a collection with the same resume value. `Raise` unwinds. `Corrupt` ends the process |

A step of a native frame that asks for something changes nothing. The counter moves on only when the request has been made, so after `NoSpace` the step runs again as it was. What an `Item` or a `Resume` gave is pushed on the slots, with a flag that says whether it ended the iterator, and is then the return value and no item. An instruction that needs the outcome of a call, such as `FOR_ITER` over a generator, keeps its instruction offset and is executed again with the resume value. An ordinary call has a shorter way. The offset of the caller stays on the call, so the caller's handlers see the call as the instruction that raised. The frame of the callee records how far to move that offset when it returns, and then the outcome is pushed.

**Unwinding.** `Raise` looks for a handler from the top frame down. A Python frame has its handlers in its region. In a Python frame it drops the handlers that are running, then enters the innermost one left: it cuts the operand stack to that handler's depth, keeps the exception in the handler and pushes it. The current instruction is the one that raised or made the call. One step unwinds one frame at most, so a deep stack costs fuel as it goes. `raise` alone raises the exception of the innermost handler of its frame that has one. `END_FINALLY` pops the handler and, by the operand on top, goes on (`None`), goes on with a pending jump or return (markers) or raises again (an exception). A native frame is dropped, unless its operation has a function for exceptions that pass through. That function gets the class and may give the value that the operation ends with instead. `close` is such a case. A generator that ends needs none, because its end is an outcome and no exception.

**Generators.** A generator is a block with the position of its frame and the region of its function (`vm/generator.rs`). A call of a generator function binds the arguments as any call does and copies the region into the block, and no frame is made. Resuming copies the region to the top of the stack and puts a frame there, and `yield` copies it back. While the frame runs, the block holds no values, so it keeps nothing alive that the frame has let go of. A generator that has ended gives back the room of its region. One that dies in a collection runs no `finally`, as in MicroPython.

The frame below a generator's frame is the one that resumed it. A Python frame stays at its instruction, which says what to do with the outcome: `FOR_ITER` pushes an item or leaves the loop, and `YIELD_FROM` passes an item on or takes the return value. A native frame has moved its step counter on, and gets the value with the flag that says whether it is an item. So delegation needs no Rust recursion, and each level costs a step of its own. An exception that leaves a generator's frame ends the generator, and a `StopIteration` becomes `RuntimeError` (PEP 479).

**Sending and throwing.** The methods of a generator and `next` are stepped operations. A generator remembers whether it stopped at a `yield` or inside `yield from`. An exception thrown into a delegation goes on to a generator below it, one frame for each step. When that one returns instead, a thrown `GeneratorExit` is raised again in the delegator. An iterator of a class of the program gets `send`, `throw` and `close` if it has them. A built-in iterator takes nothing, so the exception is raised at the `yield from`. As in MicroPython, `throw` into a generator that has ended raises `StopIteration` and not what was thrown.

**Waiting.** A step of a native frame can say that it waits for an operation, which the host started for it and named by a number. `Vm::run` then returns `Waiting` with that number, and no fuel is used until `Vm::deliver` gives the result, which is pushed on the slots of the frame. Only small integers, `None` and `bool` can be given, so nothing from outside has to be kept alive. An operation reads anything larger from the host in its next step.

A number names one wait. It is free again only after its result has been given to `deliver`, or after the operation has been cancelled and no result of it can come any more. A finished operation whose result is still queued at the host keeps its number, because a late result would end a new wait with the same number. An exception can end a wait without a result. `Vm::waits_for(operation)` says whether the program still waits. The host asks after each `run` for every operation that is open, and cancels one that the program does not wait for. The operations of RS30 learn of their end this way. While a call runs above a wait, `Vm::raise` goes to the call first, and `deliver` still answers `true` for the wait below until an exception reaches its frame.

**Calls from Rust.** `Vm::interrupt(function, arguments)` asks for a call on top of the process. The VM makes its frame, a stepped operation, before the next instruction or while the process waits. A native frame on top says before which of its steps a call may start (`object::Calls`, a field that every operation has to fill): the steps of a `LONG_JOB`, which can go on practically without end, the steps that ask an iterator for its items (`list`, `tuple()`, `sum`, `any`, `all`, `in`, unpacking, the collection of `*` arguments, `join` while it collects, `extend`, `bytes()` and `bytearray()` of an iterable, and `enumerate`, `zip`, `map`, `filter` and `reversed`), and any step while it waits. A `TEXT_JOB` is judged by its operands instead: a call starts before any of its steps when they cannot change, which is a `str`, `bytes` or a static value, and never when one of them is a `bytearray`, which it reads or writes. A `memoryview` counts as what it is a view of, and a shared buffer as one that can change. A tuple, which is the prefixes of `startswith`, counts as fixed: the job reads only a `str` or `bytes` in it and refuses anything else. The frame below the `TEXT_JOB`, which asked for it, has to let a call in as well. A block that the job builds has no other owner yet and does not count. Elsewhere the call stays pending, which the host sees with `Vm::call_pending`: a job over a `bytearray`, the writing part of `join`, `print`, `format` and the number functions keep lengths and offsets of values that a call could change. Most of them are linear in the size of the arena, so the call waits a short time. `int(text)` and `str(int)` are quadratic and have a cap. A search in a `bytearray` is not so bounded: it costs up to the product of the two lengths, and it can hold a call for as long as it takes. `Vm::raise` still ends it. The frame table needs room for that frame and for the frame of the call, and the value stack for the first. A call whose region does not fit the stack raises the recursion error, which counts as an exception that left the call. While the program waits and there is no room for the two frames, or for the slots of the first one, the call stays pending and `run` keeps returning `Waiting`. The host sees with `Vm::call_pending` that the call has not started. When the call returns, the frame below is as before, still waiting or in the middle of its code, and does not see the value. A result that arrives in between goes to the frame that waits for it, below the call.

One call can be pending at a time, and `interrupt` answers `false` for another. Only one runs at a time, as MicroPython locks its scheduler during a callback, so a pending call starts when the running one has ended. An exception that leaves the call is kept and raised in what was interrupted, at the points where one from `Vm::raise` is taken. No call starts while an exception waits, so a later call cannot get it or catch it. A program that ends before an exception of a call was taken ends as `Failed` with it. A class from `Vm::raise` that was not taken is dropped then, and so is a pending call. `Vm::raise` replaces an exception of a call that still waits. The other way round, when the host calls `Vm::raise` while a call still runs and the call then raises by itself, the exception of the call is dropped, because the one from `Vm::raise` already waits. If the program then ends without taking it, `run` returns `Finished`. A program that ends with its own uncaught exception reports that one, and not the exception of a call that still waits.

A function that the host keeps to call later has to be a root, see [Kept functions](#kept-functions). `interrupt` with a value that has been collected is a fault of the host.

**Forced stop.** Dropping the VM runs no `finally`, `__exit__` or generator, and closes no handle by itself. The owner of the VM then closes the handles of the process, cancels the operations that it started for it and forgets the function values that it has kept.

**`with`.** `SETUP_WITH` and `WITH_CLEANUP` each call Python, so they run several times. A byte in the frame says how far they are, and it is cleared when the offset moves. `SETUP_WITH` replaces the manager with `__exit__` and its `self`, calls `__enter__`, then sets up a `finally` handler below its value. `WITH_CLEANUP` puts the three arguments behind `__exit__`, calls it and leaves what `END_FINALLY` expects. While `__exit__` runs for an exception, the handler keeps the exception, because the call consumes its arguments.

## Running

```text
Vm::run(fuel) -> Spent | Waiting(operation) | Finished | Failed | Corrupt
Vm::deliver(operation, result)
Vm::interrupt(function, arguments)
Vm::end_with(function)
Vm::raise(exception_type)
Vm::print_exception(fuel)
```

`run` is the only way to make progress. It is either in the program or in a collection, and both use fuel. It loads the program first, one piece of the loader per step, then gives the module its frame. A step is one piece of the loader, one instruction or one piece of a collection, so with a fuel of 1 the VM does one of them. `end_with` is a last call, for what runs when a process ends: it starts as soon as the top frame lets a call in, then drops every frame, and an exception that the program has not handled by then goes with them. Its return ends the program and so does an exception that leaves it, and it also runs after the program has ended. So it starts over a call that hangs and when the stack or the frame table is full. A frame that waits always lets it in. A built-in that lets no call in ends by itself first. `is_loading`, `host`, `call_pending`, `in_call` and `call_stuck` tell the owner where the VM stands.

Dropping the VM is the forced stop. It runs no Python code. System objects are closed by the owner of the handles, by process.

## Modules

A built-in module is a `static` table (`module::Module`) of static names and members: an immediate value, a float, a text, `bytes`, a function (`bind::Function`) or a submodule. The VM has a list of its own modules, and the owner adds its list with `Vm::with_modules` before the program starts. `#[py_module]` of `zeniba-macros` writes the tables.

- **Immediates.** A module object and a function of a module are values of a class of their own, so they cost no memory and are told apart from the static objects above by their class bits. The 27 bits of the index are the number of the module in the two lists (9 bits), the member (10 bits, 0 for the module itself) and a method (8 bits, 0 for the member itself). So there are at most 512 modules of 1022 members.
- **Made when read.** A float, a `str` that is no static name and `bytes` are made at each read, so `math.pi is math.pi` is `False`. MicroPython keeps one object in its table.
- **Names.** All names of modules and members are in the one list of static names. A table takes them with the `const fn` `names::required`, which does not compile for a name that is missing. `module::Module::new` does not compile for a table that is out of order or has a name twice; `module::ordered` puts it in order. All three are for constants only, where their checks happen at compile time. A member is found by binary search, a module by a look through the short lists.
- **Attributes.** `__name__` is there for every module. A store or a delete raises `AttributeError`, as for a built-in module of MicroPython. `__dict__` is missing.
- **`import`.** A dotted name goes through the submodules of the first module, as `MICROPY_MODULE_BUILTIN_SUBPACKAGES` does. A name in a built-in module that has no such submodule is `ImportError`. A module that is not in the lists, and a relative import, are looked for in files (below). `from a import *` stores the names without a leading `_` in a frame of its own, one in each step, because the dictionary that takes them may be long and grows in pieces. It leaves `sys.path` out, as MicroPython does. `import sys.implementation` works here and raises `ImportError` in MicroPython.
- **Submodules** have their full name, such as `net.wifi` for the member `wifi` of `net`, and `Module::new` checks it. So no search at the top level finds one by its last part. The owner's list is a `module::ModuleList`, which does not compile when a submodule is missing from it, a name is there twice or it is too long.
- **`sys.modules`** is an empty dictionary that `import` looks in before the built-in modules, under each prefix of a dotted name. What a program puts there may be any value. `from x import y` then loads the attribute, also through a property, and a missing one is `ImportError`. `from x import *` of such a value takes its `__all__`, else its `__dict__`. Built-in modules are not added to the dictionary, as in MicroPython. One rare case differs: `sys.path = None` makes the next import a `TypeError` there and not here.

### Modules of files

**The host** gives the files through `Host::files`, two calls: what is at a path, and a piece of a file into a buffer. Each may answer at once or with the number of an operation. The VM then waits and makes the same call again, which may answer later once more, for the program and a call from outside can wait for files at once. The trait knows no folders of apps and no rights. `zeniba-host` reads the files of the computer. A host without files leaves only the built-in modules.

**A module** of a file is a block with its dictionary of globals. A load of an attribute takes the dictionary, then `__dict__`, then calls `__getattr__` of the module. `__main__` is such a block around the globals of the program, and is not in `sys.modules`.

**One frame** (`vm/files.rs`), which is also `__import__`, does what `builtinimport.c` does, in the order of the reference: for each part of the name `sys.modules`, the built-in modules that no file replaces, then for each entry of `sys.path`, or in `__path__` of the package, a folder, a `.py` file and an `.mpy` file. `json`, `random`, `struct` and `time` come behind the files. A module goes into `sys.modules` before its code runs. When it fails it is taken out, only it, as there. An import gives the module that it has made, also when the module has put something else into `sys.modules`.

**Files come in pieces.** `stat` gives the size, one allocation takes it without clearing it, and each step reads 4 KiB into it. Nothing reads a byte before the host has written it: a read that ends early, or fails, raises `OSError` and the block is dropped. A host answers `Failed` for a file that has changed (see "A file that changes while it is read"). The content then goes through the build of `exec`, or through the loader, in their steps. A stop works in every step, and a call of `Vm::interrupt` can start while a file is read or built.

**Differences.** `builtins.__import__` cannot be replaced, as no name of `builtins` can be stored. A built-in module has no `__dict__`: its members are a table in flash, not a dictionary. There are no frozen modules. No part of a dotted name may be empty: `a..b` and `a.` raise `ImportError`, where MicroPython imports `a`. `__import__` takes no `bytes` as the name. A source file that is not UTF-8 raises `SyntaxError`, where MicroPython takes its bytes. A `bytes` entry in `sys.path` is a `TypeError`. A module whose `__file__` is no string prints here and raises in MicroPython. A call from outside while a file is read can see a package before its `__init__` has run: MicroPython runs no callback while it reads. The longest path, 512 bytes, is our own number; MicroPython takes its limit from the port. A file name that would be longer is not asked for, so a `sys.path` entry that leaves no room is passed over. A package folder without room for the name of its `__init__`, and a longer path that a program names, are `RuntimeError`. A `__name__` over 4,096 bytes that has no dot says `name too long` in a relative import, where MicroPython says `can't perform relative import`.

**A program that is a file** (`Vm::start_file`) gets the same frame at the bottom of the stack, with the globals of the program, `__name__` and `__file__`. It reads the file in pieces, builds and runs it, and the program ends when the frame is done. `Vm::start_module` is `-m` of MicroPython's Unix program: the frame imports the name, runs the last part as `__main__` with its own name under `__main__` for its relative imports, and then the `__main__` of a package. `Vm::is_loading` holds until the first code of the program runs, and the run may be `Waiting` before that. `Vm::run_load` is `run` that returns when loading ends. `Vm::start_source` takes a source whole, for a REPL and for what is short.

Where a program differs from MicroPython: `-m` of a package whose `__init__` deletes or replaces its own entry in `sys.modules` goes on with the package it has, where MicroPython imports `pkg.__main__` again from the start; so after `sys.path.clear()` in an `__init__` the `__main__` runs here and is an `ImportError` there. An `.mpy` file as the main program runs here, where MicroPython reads it as a source and raises `SyntaxError`. In `zeniba-host`, a script whose path is not UTF-8 is read whole before it starts and has no `__file__`.

### The modules of the VM

`sys`, `gc` and `micropython` are in the VM's own list (`system`), which the owner's list may not repeat. `sys.implementation` is a submodule, so it cannot be indexed or unpacked and has no tuple `repr`, unlike MicroPython's attribute tuple. `sys.atexit` and `sys.exc_info` are missing. `micropython` has `const` only: `schedule`, `heap_lock`, `opt_level` and the others raise `AttributeError`.

- **State of a process.** `sys.argv`, `sys.path`, `sys.modules` and the settings of `gc` are in one block that `start` makes and the collector keeps. `Vm::set_arguments` fills the first two. `sys.path = value` is the one store that a built-in module takes. Any value is accepted, not only a list, and `del sys.path` raises `AttributeError`. With an empty `sys.path`, `import` finds only the built-in modules, also for a name that is in `sys.modules`, as in MicroPython.
- **What the host says.** `sys.platform` and `sys.implementation._machine` are `Host::platform` and `Host::machine`, `"rp2"` unless the owner says else.
- **`sys.exit`** and `sys.print_exception` run in frames. The report writes the traceback one piece a step and then, as MicroPython's `instance_print` does, the result of a `__repr__` of the program alone, or else the name of the class and the arguments, which no `__str__` of the program changes. A stop from outside does not interrupt the native part of the report and is taken after it. A `__repr__` of the program, or a `__str__` of an argument, is its own code, which a stop ends, also within a long `print` there, and the report with it. The native part takes no memory, so it also works on a full heap. `zeniba-host` writes the argument of an uncaught `SystemExit` with `Vm::print_system_exit`, as `str` does. A stream as second argument raises `NotImplementedError` for RS82.
- **`gc.collect()`** starts a collection, which `Vm::run` does in pieces before the frame goes on. It returns `None`. So a run stays short and other processes go on.
- **`gc.disable()`** makes a full heap raise `MemoryError` at once, as in MicroPython. `gc.collect()` still works.
- **`gc.threshold`** is stored without an effect. The number is kept in blocks of 16 bytes and limited to a small integer: the collector runs only when an allocation fails.
- **`gc.mem_free()` and `gc.mem_alloc()`** are in bytes of the arena and count block headers. MicroPython counts blocks of 16 bytes.

`Vm::collect_garbage` does a whole collection between two runs. `zeniba-host` does so after every step with `-X gc-every-step`, which finds a value that nothing roots.

`math`, `struct`, `random` and `time` are in the VM's own list too, because `random` and `time` reach the process and the host.

- **`math`** is on `f32` with `libm`. A class of the program with `__float__` is not converted (RS13). `isclose` also takes the two tolerances by position. The exponent of `ldexp` is a number of 32 bits, else `OverflowError`. `factorial` multiplies one number a step in a frame.
- **`struct`** follows a 32-bit board: `l` is 4 bytes and `q` and `d` align to 8. A format has at most 256 bytes, 1,024 values and 8 KiB, else `ValueError`, so each function is one short step; MicroPython has no such limit. The codes `O`, `P` and `S` are refused. `e` rounds a carry and the largest subnormals correctly, unlike MicroPython. An instance of a subclass of a built-in type is taken where the reference takes it.
- **`random`** is MicroPython's generator, with its state in the block of the process. The first use seeds it from `Host::seed`, as `seed()` without an argument does. `choice` asks `len` and the item in a frame. A number below a limit is drawn until it fits, as in MicroPython: each draw is accepted with a chance of at least one half, and fuel does not count them. `randint` takes the integers of a 32-bit board, from -2^31+1 to 2^31-1, and raises `OverflowError` for the others, as the reference on such a board does. The generator moves on only when the result exists, so a step that runs again after a collection draws the same.
- **`time`** asks the `Clock` of `Host::clock`; a host without one raises `RuntimeError`. The three sleeps wait: the host gets the length, gives the number of an operation and delivers it when the time is over, so nothing blocks. `time` is in whole seconds, as with 32-bit floats. The epoch is 1970. There are no time zones, `localtime` and `gmtime` give 8 values, and `mktime` takes them back. `sleep` raises `OSError` with `EINVAL` for a negative time, infinity, not a number and more microseconds than 64 bits hold, as the reference does. `ticks_cpu` is `ticks_us`. An instance of a subclass of a built-in type is taken where the reference takes it, and `sleep` also takes one of `int`.

`json` writes and reads as MicroPython does, also with its leniency: commas and colons are space, the closing bracket is not matched with the opening one, and a value that is not one of JSON is written as `repr` writes it.

- **Frames.** `dumps` and `loads` each run in one frame with their containers in a list, so nesting takes no frames. More than 1,024 containers in one another raise `RuntimeError`, which also ends a ring. MicroPython's limit is its C stack, and `loads` has none.
- **Steps.** A long text is written and read over many steps. What is no value of JSON is made a `str` by `repr`, which `dumps` copies in pieces. `dumps` writes into `bytearray`s of about 4 KiB and joins them at the end, and `loads` reads a long string once for its length and once into its `str`. Still in one step are the growth of the arrays and dictionaries that `loads` makes and the hash of a long key. A stop is taken between any two steps. `vm.interrupt` starts a call only between two entries of a container in `dumps`, and in `loads` once the input is copied. An entry of a dictionary that is begun is written as it was, whatever a `__repr__` does to the dictionary.
- **Limits.** A separator has at most 64 bytes and a number in `loads` at most 4,096 characters, else `ValueError`. MicroPython has no such limits. The arrays and dictionaries that `loads` makes grow as those of the program do.
- **Memory.** While `dumps` joins, the pieces and the result are both there, so a result takes about three times its size.
- **Differences.** `dumps` of `bytes` that are no UTF-8 raises `UnicodeError`, where MicroPython makes a `str` that is none. In `loads` a `\\u` escape needs four hex digits, a pair of surrogates is one character and a lone one is a `ValueError`, where MicroPython takes any four characters and makes each surrogate a character. Input of `bytes` is checked for UTF-8 as a whole. A separator with a NUL character is written whole, where MicroPython ends it there.
- **`dump` and `load`** need streams and raise `NotImplementedError` for RS82.

### Functions of modules

`bind::Function` has the names of the parameters, which of them are required, whether they may be given by name and whether a rest follows, and one wrapper. `Function::invoke` binds the arguments in one place into an array of 12, and the wrapper converts them with `bind::Arg` and the result with `bind::Ret`. The errors are those of MicroPython's built-ins and do not name the function: a function with keywords has those of `mp_arg_parse_all`. A parameter with a default comes after those without, also with keywords, because a stub cannot say anything else. Conversions: `int` takes a `bool` and not a `float`, a number out of range is `OverflowError`, `str` takes `bytes` with UTF-8 text, a buffer is `bytes`, `bytearray`, `str` or a `memoryview` of one of them, and one that may be written is a `bytearray` or a view of one. Taking a `str` or a buffer pays fuel for its length.

A step runs again after a collection, so a function must take its memory before it changes anything outside the VM. The types enforce it. A function without `bind::Py` cannot reach the host. It may borrow `&str` and `&[u8]` from the arena, because it cannot allocate. A function with `Py` makes values as it goes. It asks the host through `Py::ask`, `ask_as` and `ask_with`, by a shared reference, which changes nothing, so memory may be taken afterwards. `ask_with` and `commit_with` borrow arguments from the arena together with the host. It changes the host only through `Py::commit`, `commit_with`, `commit_filling`, `commit_into` and `commit_open`, which consume the `Py`. What it returns needs no memory or was made before (`bind::Done`). Only the `bytes` that `Py::zeroed_bytes` has just made can be written to (`bind::NewBytes`). The owner's host type is found by `Any`, and another type is `RuntimeError`. A function is short, at most 5 ms.

### Handles

A handle is a block with the number that the host gave, the value of its type and the kind of the type (`handle`). The number is 64 bits, as wide as a key of `zeniba-core`, and carries its generation, so the host refuses a stale one at each call, and 0 means closed. The arena holds nothing else of the system object, so no Rust reference to one lives there.

- **Types.** A type of handles is a member of a module (`handle::PyType`), and its value is the immediate of that member. Its methods are that value with the method bits set, so neither costs memory. `h.__class__`, attributes and `repr` read the type from the block without a search, and errors name it. `ops::type_value` gives the value of the type of any value, for `type` and `isinstance`. A module takes and gives handles of a class of another module when it names it with `#[py_class(module = ...)]` on a `use`. Python cannot make a handle: calling the type is `TypeError`.
- **Kinds.** Each type has a number that no other type of the VM has, checked by `module::ModuleList::new`. A parameter `Handle<T>` compares it, so a method taken from its type refuses other handles. The host gets it with the number when a handle is closed.
- **What all have.** `close`, `__enter__` and `__exit__` come from the runtime. Each type has its own three, which take only its handles. `close` sets the number to 0 and then calls `Host::close_handle`, so closing twice does nothing. A method of a closed handle raises `OSError`. A getter is a function of the handle that is run by reading the attribute. A getter and a method cannot have one name.
- **Module state.** `Host::module_state` gives a second type beside the host, which a module names where it cannot name the host, as when that is generic. `Py::ask_as`, `commit` and their kin find the host or its state by the type. `Vm::waiting_handle` gives the number of the handle that a waiting `__next__` keeps, so a host can look at the object of a wait without keeping a number of its own.
- **Iterators.** A type whose `__next__` is a function that waits makes its handles iterators. A loop, `next` and every built-in that walks in a frame then call it, each time with a wait, and its `None` ends the walk, which no item can therefore be. The handle gives itself to `iter`, and a second walk asks the same object again. `__next__` and `__iter__` are also methods of the type: they refuse a handle of another type and any further argument with `TypeError` (the function has no rest, keywords or default, which the compiler checks), and `__next__` raises `StopIteration` at the end. A generator differs, as in MicroPython: its `__next__` is the built-in `next`, which takes a default, and it has no `__iter__` attribute. The second part of `__next__` takes the handle, which the macro requires as the first kept value, so a close while a result waits ends the walk with `OSError` and gives no item. The first part must keep the handle of its call there: the VM ends the program as for a broken state if it keeps another handle of the type. A bit in the word of the kind says that a handle is an iterator, as `is_iterator` has only the heap. What walks a value without a frame raises `NotImplementedError`, as for a generator.
- **Opening.** `Py::new_handle` takes the memory, and only then `Py::commit_open` lets the host open the object, with arguments from the arena, and takes its number. `commit_open_filling` also writes into new `bytes`, and `Py::new_pair` makes a tuple of the two before.
- **Death.** A collection reports a dead handle block, and the VM closes one that still has its number. A `memoryview` of a shared buffer holds the handle block as its owner, so the handle dies only after its last view.

### Functions that wait

A function of `bind::Call::Waits` has two parts. The first gets the arguments, lets the host start an operation and returns `bind::Waits` with its number and up to three values to keep. The second gets the outcome that `Vm::deliver` gives (a small integer, `None` or a `bool`; anything larger is read from the host) and the kept values, and returns what the call gives.

- **Frame.** The call gets a native frame (`vm/waiting.rs`) with the function and the kept values in its slots, so no collection frees or closes them. The room for the frame is checked before the first part runs, because the host must not start an operation that nothing can wait for.
- **Checked again.** The kept values go through `bind::Kept` for the second part, before the outcome is taken. A handle that was closed during the wait, by a call of `Vm::interrupt`, raises `OSError`, whatever the outcome is, and the second part does not run. The host therefore delivers a result for an operation that the close of a handle ends.
- **Exceptions.** An exception from outside drops the frame. The host sees that with `Vm::waits_for` and cancels the operation.
- **Types.** The macro makes the two parts agree on the kept types.

### Kept functions

A host that calls Python later, for a timer or an event, needs the function to stay alive. A function of a module takes it as `bind::Callable` and hands it over with `Py::commit_callback`, whose closure tells the host the number. The closure may borrow arguments from the arena. It may give back the number of a function that the new one replaces. When it returns an error, nothing is kept. The VM keeps it in a table of 16 places (`callback`), which the collection takes as roots, and the host gets a number that has its place and a generation. `Vm::callback` gives the function of a number, for `Vm::interrupt`; `Vm::release_callback` and `Py::commit_release` forget it. A full table is `RuntimeError`, also for a replacement, because the new function takes its place before the old one leaves.

`Vm::call_pending` says that a call of `Vm::interrupt` has no frame yet. That is normal while an earlier call still runs or waits. While the program waits with fewer than two free frames or without room on the stack, the call never gets one, so the owner then ends the wait or raises.

### One resolver

Code that meets a callable or a type as a value asks `module::resolve`, which takes the value and the list of modules, for the classes `Object` and `Module`. A module object, a function and a type of handles are immediates, for which `static_object` answers nothing, so it stays only where the VM's own objects are meant.

## Integers

A small integer is in the value itself. A larger one is a block of kind `BigInt`: the magnitude in 32-bit digits, the lowest first and the highest not 0, and one flag for the sign. A number that fits 31 bits is never a block, so each number has one form. `int` has the operations on both forms. Its module documentation says which are simple and which are stepped.

A stepped operation allocates everything when it starts. Its `Job::step` cannot end in `NoSpace`, but it changes its blocks in place. So the frame saves the job's slots right after a step, before it allocates anything, such as the tuple of `divmod`. The steps of `Job`, `Parse` and `ToStr` take what they did off the budget that they are given, down to 0, so the caller can charge it.

A simple operation is linear and is not sliced, as the growth of a list is not. So an operator refuses an integer of more than `MAX_DIGITS`, which is 8,192 digits of 32 bits or about 78,900 decimal digits, as an operand or as a result: `MemoryError: integer too large`. At an estimated 0.5 microseconds for a digit in PSRAM, which nobody has measured, a linear operation then takes about 4 ms. A shift, a product and a power are refused before their blocks are made, where the size is known by then. A product or a power that passes this check and ends too large is refused when it is done. The fuel is charged by the digits of the operands and the result. No integer beyond the cap can be made: the loader refuses such a constant of an image as a bad constant, the parser refuses such a literal with `SyntaxError: integer too large`, and `int(text)`, `from_bytes` and the operators check what they give. So `==`, an operand of a float operation and a key of a dictionary need no check.

**Operators.** `ops/number.rs` decides what an operator does with numbers. Two small integers are done in `ops/int.rs` without a block or a frame, unless the result does not fit. The instruction does the first piece of a job, at most `JOB_BUDGET`, which is 4,096 digit operations. A job that is not done then gets a frame, `LONG_JOB`, with the 29 slots that `Job::save` fills, and does one piece in each step. Its result goes where the result of a call goes. If the frame does not fit, the recursion error is raised.

**From a native frame.** A step returns `Step::Operator` with the operation, up to three values that its slots keep, and the step to go on with. The result is pushed on its slots, from the same step or from a `LONG_JOB` frame above it. The frame needs a free slot for it. `sum` does this. RS13 uses it for `<` and `==` in `sorted`, `max` and the comparison of containers.

**A `KeyboardInterrupt`** during a long operator drops its job. An exception from `Vm::raise`, or from a call of `Vm::interrupt`, is also taken between two steps of a `LONG_JOB`, and is raised at the instruction that started it, or that called the built-in function whose frame started it. The job has changed nothing that the program sees. This matters for `pow` with three arguments: near the cap its exponent has hundreds of thousands of bits and each of its steps of the exponent multiplies and divides numbers of 8,192 digits, so it runs practically without end, although the cap bounds its memory. MicroPython takes no exception there. A call from `Vm::interrupt` can run between two steps of a `LONG_JOB`, whose operands are numbers and cannot change. The jobs of `int(text)`, `str` and `print` take no exception and no call; the cap bounds them to seconds by the same estimate.

**Built-in functions.** `int`, `float` and `bool` are the types, and `abs`, `divmod`, `pow`, `round`, `hex`, `oct`, `bin`, `hash`, `str` and `repr` take numbers. `int.from_bytes` and `int.to_bytes` are the methods of `int`. `from_bytes` is a class method, so it gets the class also from a number. Which are simple and which take a frame:

| Simple | A frame |
| --- | --- |
| `float`, `bool`, `abs`, `hash`, `from_bytes`, `to_bytes` | `int` (a `Parse`), `str`, `repr`, `hex`, `oct`, `bin` (a `ToStr`), `divmod`, `pow`, `round` (operators) |

`int(text)` refuses a text that is longer than the digits of `MAX_DIGITS` need, with 64 characters of room, before it reads it. `to_bytes` and `from_bytes` take at most 32,768 bytes. `float(text)` reads its text in one step.

**Writing a large integer.** `print` and the report of an exception allocate nothing, so they write an integer of at most 32 digits of 32 bits, about 308 decimal digits, from a copy on the stack. A longer argument of `print` makes a frame that converts it in steps and writes it 256 bytes at a time. `print`, `str` and `repr` also write a longer one that is among the arguments of an exception in full. The report of an uncaught exception writes it as `...`.

**Still missing.** `parse` leaves out the white space in front and behind before it allocates. It does not check the rest first, so a long text that is no number can end in `MemoryError` where MicroPython raises `ValueError`.

A large integer as an index, or as the count of a repeat, raises `OverflowError`. It is a key of a `dict` or `set`.

| Python | Function |
| --- | --- |
| `+` `-` `*` `//` `%` `**` | `add`, `sub`, `mul`, `floor_div`, `modulo`, `pow` |
| `divmod(a, b)`, `pow(a, b, m)` | `divmod`, `pow_mod`. `pow` with three arguments refuses a `bool` with `TypeError: pow() with 3 arguments requires integers` |
| `&` `\|` `^` `<<` `>>` | `and`, `or`, `xor`, `shl`, `shr` |
| unary `-` `~`, `abs` | `neg`, `invert`, `abs` |
| `<` `<=` `>` `>=`, `==`, truth, `hash` | `compare`, `eq`, `truth`, `hash` |
| `int(text)`, `int(text, base)` of a `str` or `bytes` | `parse` |
| `str`, `repr`, `hex`, `bin`, `oct`, the integer types of `%` and `format` | `to_str` |

| `IntError` | Exception |
| --- | --- |
| `ZeroDivision` | `ZeroDivisionError: divide by zero`, which is `Error::ZeroDivision` |
| `ZeroModulus` | `ValueError: divide by zero` |
| `NegativeShift` | `ValueError: negative shift count`, which is `Error::NegativeShift` |
| `NegativePower` | none: the result is the float power (RS12b) |
| `Overflow` | `OverflowError: overflow converting long int to machine word` |
| `NegativeUnsigned` | `OverflowError: can't convert negative int to unsigned` |
| `BytesOverflow(n)` | `OverflowError: value would overflow a n byte buffer` |
| `InfinityToInt` | `OverflowError: can't convert inf to int` |
| `NanToInt` | `ValueError: can't convert NaN to int` |
| `Syntax(base)` | `ValueError: invalid syntax for integer with base <base>` |
| `Base` | `ValueError: int() arg 2 must be >= 2 and <= 36` |

A `Fault` in place of an `IntError` goes on as it is. A result that no arena can hold is `NoSpace` before any work, which ends in `MemoryError`.

## Floats

A float is a block of kind `Float` with the bits of one `f32`. `float` has the operations, on `f32`. `operand` turns a `float`, an `int` of either form or a `bool` into one. As in MicroPython, an `int` next to a `float` becomes a float, also in a comparison, and two integers that are divided with `/` are both converted first. An integer beyond the largest float becomes infinity without an error. So `1 / 3` is the `f32` quotient, and `10**100 / 10**99` is NaN.

`core` has no `powf`, `floorf`, `ceilf` or `rintf` for `f32`, so these come from the crate `libm` without its assembly. `%` of `f32` is `fmod` and is in `core`. RS16 takes the other functions of `math` from the same crate.

`float::parse` reads text for `float()`, for constants, and later for the lexer and `json`. It takes what MicroPython takes, its quirks too: `.` is 0.0 and `1e ` is 1.0. It keeps 128 significant digits and a mark for the rest, and `core` rounds those to the nearest float. It is one pass over the text and is not sliced.

**Connected.** A float constant of an image becomes a float, and a float is a key. The operators work through `ops/number.rs`, and the built-in functions of numbers take floats.

| Python | Function |
| --- | --- |
| `+` `-` `*` `/` `//` `%` `**` | `add`, `sub`, `mul`, `true_div`, `floor_div`, `modulo`, `pow` |
| `divmod(a, b)`, `int ** negative` | `divmod`, `pow` |
| unary `-`, `abs`, truth, `hash` | `neg`, `abs`, `truth`, `hash` |
| `<` `<=` `>` `>=`, `==` | `compare`, `eq` |
| `int(x)` | `int::from_f32` |
| `round(x)`, `round(x, n)`, `math.floor`, `math.ceil` | `round`, `round_to`, `floor`, `ceil` |

| `FloatError` | Exception |
| --- | --- |
| `ZeroDivision` | `ZeroDivisionError: divide by zero` |
| `Complex` | `ValueError: complex values not supported` |
| `Syntax` | `ValueError: invalid syntax for number` |

`round` of an `int` with a negative number of digits is integer arithmetic and is not here.

## Numbers as text

`format` turns a number and a specification into a `Field`: the value with the spaces, sign, prefix and padding around it. A field takes no memory of the arena. Any part of its text can be read at any time, so one form serves all users. `print` reads it in pieces and writes them to the host. `str.format` and `%` make room for `Field::len` bytes in their block and copy into it in steps (`copy_step`), because a width can be larger than the arena. A print that is stepped keeps one offset.

`Spec::parse` reads `[[fill]align][sign][#][0][width][,_][.precision][type]`, and `Spec::percent_flag` the flags of `%`. The layout is MicroPython's (`py/formatfloat.c`, `py/mpprint.c`), with its limits on long precisions and its way of grouping only the zeros of the padding of a float.

The digits of a float come from `core`, which gives the exact value. `repr` and `str` write the shortest text that reads back as the same float. A precision is rounded from the exact value, ties to even. At most 9 significant digits are written, which tell every float from its neighbours, and the places behind them are zeros, as MicroPython writes them. The exact digits take about 1 KB of stack in `core`.

| Python | Function |
| --- | --- |
| `repr`, `str` of a float | `float_repr` |
| `e` `E` `f` `F` `g` `G` `n` `%` and no type, of a float | `float_field` |
| `b` `o` `d` `n` `x` `X` of an integer | `Spec::integer`, `int::to_str`, `integer_field` |
| `str` and `bytes` in a width | `Spec::check_text`, `text_field` |

`print` of a float and a float among the arguments of an exception, in `print` and in the report, are written with `float_repr`.

| `FormatError` | `ValueError` |
| --- | --- |
| `Invalid` | `invalid format specifier` |
| `SignInString` | `sign not allowed in string format specifier` |
| `SignWithChar` | `sign not allowed with integer format specifier 'c'` |
| `EqualsInString` | `'=' alignment not allowed in string format specifier` |
| `UnknownCode(c)` | `unknown format code 'c' for object of type 'float'` |

## Text and bytes

`string::buffer` gives the bytes of a value that has them: a `str`, `bytes`, `bytearray` or a `memoryview` of one of them. Operators, methods, `int`, `float` and `int.from_bytes` ask it and not the kind of a block. A `memoryview` of a shared buffer has its bytes outside the arena, and `buffer` gives none for it.

**The size limit.** Work on a text is linear in its data. One step does about `text::TEXT_STEP`, 16 KiB, of it: bytes copied, compared or scanned. At an estimated 5 MB/s for a loop over bytes in PSRAM, which nobody has measured, that is about 3 ms and leaves room in the 5 ms of a run. Fuel is charged as for any other work, 1 for 64 bytes.

**Jobs.** A `text::Job` is one operation with its state: what it does, a phase, five values and eight numbers. It fits `text::SLOTS` slots. The instruction, or the built-in that asks for it, runs steps of the job until `TEXT_STEP` is used up. A job that is done by then has its value at once. One that is not gets a frame, `TEXT_JOB`, which does one step at a time and takes an exception from outside between two steps, as `LONG_JOB` does. So a short operation and a long one are the same code, and no operation has to know its cost in advance.

- A step allocates before it changes anything that Python can see. After `NoSpace` it runs again from the state that was saved, so it may copy or scan a piece twice.
- A result is allocated once, with a checked size, and then filled. A size that no arena holds is `NoSpace` and ends in `MemoryError`.
- A step of a job in a frame that appends to a list does one append and ends, so that no item is added twice after `NoSpace`. A job that its instruction runs appends on until `TEXT_STEP` is used up, an item counting as 32 bytes, because the instruction makes a new list when it runs again. So a short `split` needs no frame.
- A search counts each byte that it compares and keeps how far it got in the needle. It is the plain search of MicroPython, so it can take the product of the two lengths, but never in one step.

A position in a `str` is found by walking its bytes, as MicroPython does. So `s[i]` costs `i` characters, from the end for a negative `i`, and a loop over `s[i]` is quadratic. There is no index of characters.

**Shared results.** An empty `str` is the static name and a `str` of one character is interned, as the items of a `for` loop are. Other results are new blocks, also where MicroPython would find a name with the same text. Only `is` can tell.

**Who is simple.** `b[i]`, `len` of `bytes`, `bool`, `chr` and `ord` of a short text are done in one step, because their cost does not grow with the data. Everything else that looks at a text is a job: `+`, `*`, `in`, the comparisons, `s[i]`, slices, `len` of a `str`, `hash`, `repr`, `encode` and `decode`. `str` and `bytes` as constructors keep a job in their own frames. `bytes()` of an iterable takes one item in a step. `str.format` and `%` are native frames of their own (`vm/format_stepped.rs`), described below. `len`, `hash`, `ord`, `str.encode` and `bytes.decode` are a `TextFn`: a simple function that may answer with a job. `print` gets a frame when it has `sep` or `end`, a large integer or more than `TEXT_STEP` of text.

**Methods.** A method of `str`, `bytes` and `bytearray` is a `TextFn`, one object for each of the three types, so that `str.upper(b"a")` is a `TypeError`. It checks its arguments and begins a job (`text/methods.rs`, `text/scan.rs`). `join` is a native frame: it collects the items of any iterable into a list, which may run Python code, then adds up their sizes and writes them into one block. `split`, `rsplit`, `splitlines` and `partition` make their items one after another, and one that is longer than the step is copied by the next steps. `rsplit` with a limit collects from the end and then turns the list round. `splitlines` is the one method that takes a keyword.

**`str.format` and `%`.** One native frame (`vm/format_stepped.rs`) does both. `%` is an operator that asks for that frame, and `format` is a method whose call packs the positional arguments into a tuple and the keywords into a dictionary. An f-string is a call of `format` after the lexer. MicroPython has no `format` built-in. `bytes` has both `format` and `%`.

- The text goes into one block that starts with the length of the format string and 32 bytes and doubles. It is moved in pieces of `TEXT_STEP`. A field wider than the largest arena is `NoSpace`.
- A step does about `TEXT_STEP` bytes of work and then saves its state. It writes behind the text that the saved state has, so a repeat after `NoSpace` writes the same bytes. The end of a nested specification takes text back, and its step ends at once.
- A value that is no `str` and is written by its `str` or `repr` is asked for by a call of `str` or `repr`. What RS13 adds to those works here too. A value with a specification and without a conversion has to be a number, a `str` or `bytes`.
- Nested specifications go 4 deep, then `RuntimeError`. MicroPython goes as deep as its C stack.
- An exception from outside is taken between two steps.

**`bytearray`.** A small block with the length and a `bytes` block that holds the data and has room to grow (`bytearray.rs`). Its identity stays when the data moves. `append` doubles the block when it is full, in one step, as a list does.

- The jobs read a `bytearray` as `bytes`. A job that works for one marks itself, and what it makes is handed out as a `bytearray`: results of methods, slices, `+` and the pieces of `split` and `partition`. The `bytes` that a job makes is new, so wrapping it shares nothing.
- A slice is a copy. `+=`, `extend` and the store to a slice are one job, the splice: it builds the result behind the old bytes or in a new block and changes the length last. So the source may be the `bytearray` itself, and a step that runs again after `NoSpace` changes nothing twice. A replacement of the same length of at most `TEXT_STEP` bytes is written in place, so a store of a few bytes does not copy the whole `bytearray`. A shared source is never written in place: a host that stops giving its bytes leaves the `bytearray` as it was.
- A short splice is done by the instruction. A long store to a slice runs in a `TEXT_JOB` frame, and the instruction runs once more to drop what the frame left. `+=` and `extend` always have a frame of their own, because they also take any iterable, item by item. What was taken stays if a later item is wrong.
- No Python runs between the steps of a job, and no call of `Vm::interrupt` starts there, so nothing changes a `bytearray` that a job reads or writes, also through a `memoryview`. Python can run above a frame only where the frame asks for an item or calls `str` or `repr`: `join` measures its parts after it has collected them all, `extend` appends at the length that the `bytearray` has then, the collectors fill a block of their own, and `format` walks a copy of a `bytearray` pattern, which it makes in one step, and reads the length of an argument after the calls for its field. An operation that keeps a length across such a point has to copy the `bytearray` first.
- `append` and a splice at the end ask for twice the size. MicroPython falls back to the exact size when it has to; here that is a `MemoryError`, although the exact size might fit, because a step does not know that it is a repeat after a collection.
- An item or `append` keeps the low 8 bits of any `int`, as MicroPython does without a check.
- `bytearray` is not hashable. It is equal to anything with the same bytes, a `str` too, and `<` with what has no bytes is `False`.

**`memoryview`.** A block with a start, a length and the owner, which is a `str`, `bytes` or `bytearray` (`memoryview.rs`). It holds no address. A view of a view copies these, so views do not nest, and a slice of a view is a view of the same owner. Only the item type `B` exists. The other types come with the module `array`, as a type code beside the start and the length.

- **A `bytearray` that changes under a view.** A view keeps its start and its length, so `len` never changes, and every access looks at the block that the owner has now. Nothing outside the present bytes of the owner is read or written.
  - The owner grows (`append`, `extend`, `+=`, a store to a slice that is longer than the slice), and its data may move: the view shows the present bytes at its positions, and writes go there. MicroPython keeps the view on the old memory once the data moved, so it shows old bytes and loses writes.
  - The owner shrinks (a store to a slice that is shorter): an item that the owner still has is read and written as usual. An item beyond the end, a store to a slice that reaches beyond it, and everything that reads the whole view (`bytes()`, a comparison, `hex`, `int`, `decode`, a slice store from it) raise `ValueError`. So does a loop over the view when it comes to the end of the owner. MicroPython reads the memory behind the end.
  - The owner is long enough again: the view works again.
  - A slice of a view and a view of a view read nothing, so they are made in any of these states.
  - `bytearray` has no other way to change its length. One that is added, such as `del` of a slice, falls under the same rule, which looks at the length only.
- Items can be stored through a view of a `bytearray` only. A store to a slice has to have the length of the slice, and is the splice of the owner.
- A view of a **shared buffer** holds the handle of the buffer as its owner, which `new_shared_view` and `Py::shared_view` take. The host reads it with `Host::read_shared`, which gets the kind and number of the handle, copies a piece and says how much, or nothing for a buffer that is gone (`ValueError`). Reading a view whose handle was closed raises the same `ValueError`: for the code that reads, the buffer is gone either way. The host therefore need not keep a closed buffer readable. `len`, items, slices, iteration, `bytes()`, `bytearray()`, `memoryview()` and as the source of `extend`, `+=` and a store to a slice work. Everything else that would read it, such as a comparison with something that has bytes, `+`, `in` with it as the item, `hex`, `int` and `decode`, raises `NotImplementedError`, so a program copies it with `bytes()` first. RS31 connects the host function to the buffers of the kernel.
- A function of a module that takes a buffer (`bind::Buffer`) takes a view and raises for one that it cannot read, as above. One that writes (`bind::Writable`) takes a view of a `bytearray` and writes its bytes.
- A view is not hashable and prints as `<memoryview>`. It has the method `hex` and the attribute `itemsize`.

**Still in one step:** the hash of a key that a dictionary looks up, the hashes of the names of all keywords that a function takes into `**k`, the growth of a list, such as the one that `join` and `split` fill, and of the block that `bytes()` or `bytearray()` collects an iterable in, the growth of a `bytearray` by `append`, the copy of a `bytearray` that `format` walks, the name, the specification or the flags of one field of a format string, `float()` and `int()` of a text, and the `str` that `args` makes of a message with a long name. So are the copies that `__dict__` and `type(name, bases, dict)` make, with the look at every name of a new namespace, the look-up of a name in a dictionary with very many deleted keys, the copy that `dict.copy`, `set.copy`, `|` of dictionaries and the operators and methods of sets begin with, the hash of a `frozenset`, the look of `set.pop` for the first key behind those that are gone, and the look-up of a name in a dictionary whose names a program chose to have one hash. With keys that a program chose to collide, one look-up, insertion, placement of a rebuild or copy of a dictionary is one step that reads many places. A dictionary counts what it reads past the first few places, and the bytes of the keys that it compares, and the step that did it pays. In the compiler, a block that grows, such as the image, the table of constants, the work stack or the list of scopes, is made, cleared and copied in one step, which is charged, and so is the clearing of the block of labels. In the compiler these are the growth of the buffer of the lexer and of the image, which double, and the reading of a float literal, each in proportion to its length.

## Sequences and iterators

**Moving items.** What copies, repeats, joins, replaces a slice or reverses is one job (`seq::Job`) that writes at most 4,096 items a step. Its new block is made before the first item, filled in order, and given to the list with its length at the end. A change within a block moves the items in place. A job that is longer than one step runs in the frame `SEQ_JOB` from its first item on. That frame calls no Python, allocates nothing, takes no exception from outside and lets no call in, so no program sees a list that is half moved. A step of an operation that would run such a job asks for it as for any operator (`Reply::Seq`). A list that loses items with `del`, `pop` or a shorter slice gives half of its room back when it is three quarters empty or more; `clear` frees the block.

**One door for iteration.** `ops::get_iter` makes an iterator of a value, and an instruction or a native frame asks for the next item: `FOR_ITER`, `YIELD_FROM` and `Step::Item`. So `in`, `list`, `tuple`, `extend`, `+=`, unpacking and `*` arguments take any iterable. Unpacking and a `*` argument that is no tuple or list make a list of it first, in its place in the operands, and then the instruction runs again. An operation that has to walk or to call answers `Reply::Frame` with the stepped operation that does it.

**Iterators of built-ins.** `enumerate`, `zip`, `map`, `filter` and `reversed` make a block (`Kind::Adapter`) that says which one it is and keeps what it goes through. It has no frame while it waits. To take an item the VM pushes the frame `ADAPTER_NEXT` with the block in the place where a generator's frame has its generator, so the frame below gets the item or the end as from a generator. A call of `map` or `filter` is a call of that frame, and a `map` over a `map` is as deep as its nesting: the frame table ends it. As in MicroPython, a `StopIteration` from a function that such an iterator calls ends a `for` loop, ends a `yield from` with its value and passes through `list`.

What a native frame does after a call reads lengths and items again: a function that `map` calls can change the list that `map` walks. A frame keeps a position, never a block of the list.

## Containers

**Walks.** `==`, the orderings, `in`, `count`, `index`, `remove`, the hash of a tuple and `repr` walk containers in native frames (`vm::compare`, `vm::display`). A frame keeps the containers, positions and counts, and reads every length and item again after each step. A `bytearray` that `str` or `repr` writes into grows over several steps once it is long (`bytearray::grow`), which only that writer can reach. It grows at the same moment and to the same size as in one step, so it takes no more memory than that, and a long walk over deleted entries of a dictionary is split too. A stop is taken between the steps, also while `print` writes a long value. The report of an exception takes none, so it comes out whole: it writes to the host with a sink of `NULL`, `print` with `display::PRINTED`. A few lists can hold one another so that the report has no end. After 32,768 nested values a stop ends it. A nested value gets a frame of its own, so there is no recursion in Rust, and a structure that is too deep raises the recursion error. One step compares at most 32 pairs of simple values. `remove` takes away the item at the position that compared equal, as MicroPython does, also if the `==` has moved the items meanwhile, and raises `IndexError` if the list has become too short. A search over a list that shrinks can pass over an item, in CPython and MicroPython too. `remove` then raises `ValueError` although an equal one is there, as CPython does. MicroPython goes on with the old length and reads slots that `list_pop` has cleared, so what it does then is not sure. `index` gives the position that it compared.

**Dictionaries from Python.** `ops::table` is the door to a table for a key that a program gives: `in`, a method, a frame, and a subscript that loads or deletes. A store of a subscript that needs no frame goes to `ops::types::store`, which grows the table in steps. `ops::table` checks the key and answers at once, or with `Reply::Keyed` for a look-up that only a frame can do. `dict` of a source, `update`, `|`, `|=` and `fromkeys` are the frame `FILL` (`vm::fill`). It takes one item at a time, so a source may be any iterable, and it stores each pair through that door. A dictionary source is read by position. What was stored before an error stays stored.

**Views.** `keys`, `values` and `items` give a block (`Kind::View`) that says which one it is and keeps the dictionary. A walk of a view is a walk of the dictionary by position, so a change meanwhile can make it skip or repeat keys, as in MicroPython. It never fails, and it ends unless the program keeps adding keys until memory runs out. `items` makes a tuple for each entry.

**Keys that need a frame.** Tuples, frozensets and instances, and a simple key that a stored one may be equal to by its `__eq__`. `KEYED` has the dictionary, the key, the value to store and what to do, then a `dict::Search` and the answer of `==`. It hashes the key, searches, asks for `==` for a candidate and, when the table has changed meanwhile, searches again. The hash of a `frozenset` is the sum of the hashes that its table stores, so it needs no frame of its own, and the `__hash__` of its members is not called again. A look-up in a table that never had an entry calls no `__hash__`, as in MicroPython. An unhashable key is still refused there, and a `tuple` key is still hashed. `KEY_HASH` hashes an instance, as `class::key_rule` says: with `__hash__`, as the value of its built-in base, or by identity. A `str`, number, `tuple` or `frozenset` base gives the hash whatever `__eq__` the class has, as in MicroPython. Another class with `__eq__` and no `__hash__` is unhashable. A set display with such a key is filled by `FILL` from a list of the operands.

One difference from MicroPython is meant. While a dictionary there has only interned strings as keys, such as the ones written in the source, it answers a look-up with a key that is no `str` at once, without its `__hash__`: `get`, `in`, `[]`, `pop` and `del` all take the key as missing. Here the answer does not depend on the other keys, as Python's rules say. With a class `Name` whose `__hash__` and `__eq__` match a text, `{'title': 1}.get(Name('title'), 'missing')` gives 1, where MicroPython gives `'missing'`. And a `__hash__` that raises passes its exception on, where MicroPython gives the default. After an `int` key was stored, MicroPython does both as here.

**Sets.** A `set` or `frozenset` (`Kind::Set`, `Kind::FrozenSet`) is a block that keeps its keys in a dictionary with `None` as every value. The two compare and combine as one type. Their operators and methods are in `set_methods`, after `objset.c`. All that walk an iterable are `FILL`, which has the set and looks its dictionary up again for each key. `&`, `intersection` and `intersection_update` gather the common keys in a second dictionary and then move them into the dictionary of the result, which stays the same object, so a search that is under way there begins again. A new result of these is a `set`, also from a `frozenset`, as in MicroPython. `issubset` and `issuperset` of something that is no set take all of its items first. A set that changes during a walk is walked by position, like a view.

**Sorting.** `list.sort` and `sorted` work on copies of the items and of their keys. The list is written once, at the end. Until then the program sees it as it was, and a change by the program raises `ValueError` there.

**Bounds.** The loops that copy all items of a list in one step, before and after a sort, are bounded by the size of the arena and are charged.

## Differences from MicroPython

These are on purpose and stay.

- MicroPython prints the exception that leaves a scheduled callback, and the program goes on. Here it is raised in the program that was interrupted, as CPython does for signal handlers.
- A call whose arguments do not fit the value stack, such as one with a very large `*args`, raises the recursion error. MicroPython puts the arguments in the heap.
- A keyword name in a `**` dictionary has to be a `str`. MicroPython also takes `bytes`, only because of how its text types work, and here it is a `TypeError`.
- `MemoryError` has no message. MicroPython says how many bytes it could not allocate.
- A traceback keeps 32 entries. MicroPython keeps as many as it has memory for.
- The address in the `repr` of an instance, a function or a generator is the value of the object in the arena, so it is a small number.
- A class has at most 64 entries in its order and at most 64 bases. More raise `RuntimeError`.
- A class name of more than 255 characters is accepted. MicroPython raises `RuntimeError`.
- `hasattr` and `getattr` with a default take an `AttributeError` that a getter or a `__get__` raises as a missing attribute. MicroPython then answers that there is one, and gives the property or descriptor itself. For a property without a getter both do as MicroPython.
- The arguments of an instance of an exception class are there as soon as it is made. A `__init__` of the class can read `self.args` before it calls `super().__init__`, where MicroPython raises `AttributeError`. A `raise self` in `__init__` before that call raises the instance, where MicroPython raises `TypeError`. A `__new__` of the class does not change what `print` writes: MicroPython can write `<function>` there. With `def __new__(cls, *a): return super().__new__(cls)` and no `__init__`, `raise` of the class raises the instance, where MicroPython raises `TypeError`.
- `__set_name__` calls run in the order in which the names were stored. MicroPython walks its table of the namespace.
- A property, a descriptor, `__setattr__` or `__delattr__` can be stored to a class that others already inherit from, and so can `__set__` and `__delete__`. MicroPython raises `AttributeError` for the first of them that such a class gets.
- `super().__init__()` of a `list` or other built-in base raises `TypeError` when the first argument of the method is no instance with a built-in base, such as the class in a `classmethod` or an exception. MicroPython returns `None`, and gives an exception new `args`.
- An instance with a built-in base counts as the value of the base on either side of an operator, in an unbound method, as the number of a format, in `+=` and as an index. MicroPython takes it only on the left of an operator, and raises `TypeError` in many of the other places.
- A function that reads its argument by its kind and does not ask for the value of the base refuses the instance, for example `"".join` of a list that holds one.
- The argument of `%` is not replaced by its value, so that `%s` and `%r` call the `__str__` and `__repr__` of its class. As in MicroPython, an instance of a `tuple` subclass there is one argument.
- A look-up of an instance of a `str` subclass finds an equal `str` key in every dictionary. MicroPython does not in one whose keys are all names.
- A key that is the stored object itself is found without asking, so `x in {x}` is `True` for a NaN or for an object whose `__eq__` says `False`.
- The `__eq__` of a key is asked only when the two hashes are equal.
- With a `str` subclass as a key, the format `%(a)s` and an attribute that `type` made from such a dictionary do not find it.
- A set display of more than eight items is filled by a frame.
- A `__call__` that is a built-in function or a `staticmethod` is called. MicroPython refuses some of these.
- The traceback of a `StopIteration` that a `__next__` raised to `next` has no line for `__next__`.
- Only a `__setattr__` or `__delattr__` of a class takes over stores and deletes, as in CPython. MicroPython uses the instance's own function when its class has some other special accessor.
- A `__get__` that is stored to the class of a descriptor after the class that holds it was made is used.
- A class that is a class attribute and defines `__get__` in its own body is given as it is.
- `staticmethod(property(f))` gives the property.
- A `__getattr__` that is itself a property raises `TypeError`.
- A special method of a descriptor or of attribute access (`__get__`, `__set__`, `__delete__`, `__setattr__`, `__delattr__`, `__getattr__`) that is itself a property or descriptor is called as it is.
- A `staticmethod` of a property as a class attribute is not unwrapped for a store or delete, and a `classmethod` of a descriptor is not resolved against the class.
- `__set_name__` of a class that is used as a value is not called, and the `__class__` cell is filled before the `__set_name__` calls, both as in CPython.
- A method bound more than 16 times over raises `RuntimeError`. `C.f()` can pass one receiver more than a saved `f` can, because the call instruction brings one itself.
- `object.__setattr__` and `object.__delattr__` refuse a name of more than 255 bytes, as `setattr` and `delattr` do. MicroPython accepts it there.
- `c.__class__ = 7` stores the value, and reading `__class__` still gives the class. MicroPython gives 7 to `c.__class__` and the class to `getattr`.
- `object.__dict__` and `int.__dict__` raise `AttributeError`.
- A class body that raises leaves the namespace of the caller as it was. MicroPython goes on storing names in the namespace of the class.
- `__dict__` of a class or an instance is a copy that can be changed, and the change reaches nothing. In MicroPython it cannot be changed.
- `type(name, bases, dict)` copies the dictionary.
- `list.sort` and `sorted` keep equal items in their order, also with `reverse`, as CPython does. MicroPython's quicksort does not. It also calls `key` again for each comparison and sorts the list in place, so its `key` sees the list half sorted. Here a list that changes while it is sorted raises `ValueError: list modified during sort`.
- A value in which tuples are nested deeper than the frame table, as a key or in a comparison, raises the recursion error.
- `min` and `max` refuse a keyword other than `key` and `default`, which MicroPython ignores. `key=None` means no key function.
- Every `MemoryError` that the VM raises for lack of memory is the same object, the one that is made at the start. `raise MemoryError()` makes a new one as usual.
- The class operand of `LOAD_SUPER_METHOD` that is not a class raises `TypeError` with `argument has wrong type`. MicroPython does not check it.
- `int` to `float` rounds to the nearest value. MicroPython adds the digits of a large integer one by one in `float`, which can differ in the last bit: it gives 2^40 for 2^40 + 2^16 + 1, and this gives 2^40 + 2^17.
- Numbers that are equal have equal hashes. A float without a fraction hashes as the `int` does, at every size, where MicroPython cuts off at 2^31. One case stays, as there: an integer that rounds to a float is equal to it under `==`, their hashes differ, and a dictionary keeps both. Integers above 2^24 can do this, small and large ones: `16777217 == 16777216.0` is true. A NaN is not equal to itself under `==`, but a dictionary finds it by the object, as MicroPython does.
- Text to float gives the nearest value. MicroPython scales a shortened mantissa in `f32`, which can differ in the last digits.
- A float, a long text or `bytes` of a built-in module is made at each read, so `math.pi is math.pi` is `False`.
- A function of a module converts its arguments after it has checked how many and which there are. `mp_arg_parse_all` converts an `int` inside that loop, so a call with two faults can report the other one.
- `**` uses `powf` of `libm`, which can differ from the badge's C library in the last bit.
- An integer has at most 8,192 digits. MicroPython has what its memory holds.
- In the report of an uncaught exception, an integer of more than about 308 decimal digits among its arguments is written as `...`.
- UTF-8 is checked strictly. `decode` and `str` with an encoding raise `UnicodeError` for surrogates and overlong forms, which MicroPython takes, and `chr` raises it for a surrogate.
- `strip` works on characters of a `str`, and `replace` of an empty `str` puts the new text between characters. MicroPython works on bytes in both, which can cut a character apart.
- `rsplit` with a limit and the separator of `hex` are checked: a `str` is not split at `bytes`, and `hex` takes an ASCII separator.
- `bytes()` with more than three arguments raises with the text for a wrong number of them, which differs from MicroPython's.
- `hex("")` raises `ValueError`. MicroPython writes a NUL byte between the digits.
- A precision of `format` or `%` cuts a `str` between characters. MicroPython cuts its bytes.
- A `str` result of `format` that holds bytes of a `bytes` argument is checked, and raises `UnicodeError` when it is not UTF-8. `%c` and `'{:c}'.format` of a surrogate raise it too, also with a `bytes` pattern.
- A key of a field or of `%(...)` in a `bytes` format string that is not UTF-8 raises `UnicodeError`.
- The message of `unsupported format character` shows `?` for a byte beyond ASCII.
- A method of a `bytearray` always gives a `bytearray`. MicroPython gives empty `bytes` for a `strip` that leaves nothing and for the empty sides of a `partition` that finds nothing.
- There is no `complex`. A negative number to a power with a fraction raises `ValueError`, and a complex constant in an image is refused.
- A float is written with correct digits. MicroPython computes them in `f32` and can be off in the last places, so its `repr` can be longer. A precision is rounded from the exact value with ties to even, where MicroPython often shows zeros from the seventh digit on, and rounds a tie either way. The zeros in front of a fraction do not count among the 9 digits.
- A `dict` keeps the order of insertion, as CPython does, and `popitem` takes the last key. MicroPython orders a `dict` by its hash table, so a loop, a `repr` and `popitem` differ.
- A `set` and a `frozenset` keep the order of insertion too, and `set.pop` takes the oldest key, where `dict.popitem` takes the newest. MicroPython orders them by its hash table.
- The hash of a `frozenset` is the sum of the hashes of its keys. MicroPython adds an address to it, so the numbers differ.
- An item of the source of `dict` or `update` that is no tuple or list is collected whole before its length is checked. MicroPython reads at most three items of it and then raises `ValueError`. So `dict([g()])` can raise the exception of `g`, and an endless `g` ends in `MemoryError`.
- `range` computes its length, its items and its slices exactly. MicroPython's 32 bit arithmetic wraps. A slice whose bounds do not fit 32 bits raises `OverflowError`, and so does a walk beyond 2^30 items.
- A store or `del` of a slice with a step raises `NotImplementedError` with the text of a load. MicroPython gives no text there.
- `list.insert` with a place that is no `int` raises `TypeError`. MicroPython reads the value as a number anyway.
- `l[1:1] = l` puts a copy of the list into itself. MicroPython can read items that it has moved already.
- A `list` keeps more room after it shrank than MicroPython, or less: the block is halved only when three quarters are empty or more.

Still open, for part e or f of RS13:

- Only `int` and `float` call `__int__` and `__float__`. MicroPython also uses them for an index, for `range` and `hex`, and in `round` and the `math` functions, where this raises a `TypeError`. It uses them in operators too, as in `1.5 + x`, `'%d' % x` and `[0] * x`. There ours asks `__radd__` or `__rmul__` of `x`, or refuses the operator.
- A `**` argument whose `keys` only `__getattr__` gives, or is a property, raises `NotImplementedError`.
- `yield from` gives the `throw` of an iterator of a class the exception instance, where MicroPython passes on what `throw` of the generator got, which can be the class. A thrown `GeneratorExit` calls `close` also when it was given as the class, as in CPython.
- `send`, `throw`, `close` and `__reversed__` that only `__getattr__` gives are not found.
- `reversed` of a class whose `__len__` gives `True` walks one item, where MicroPython raises `TypeError`. A negative length walks none, where MicroPython asks `__getitem__` for the indices below it.
- A subclass of `StopIteration` that `__next__` raises reaches `next` as a `StopIteration`.
- `dict` of an instance of a subclass of `dict` copies it, where MicroPython walks its keys and mostly raises `TypeError`.
- `float` of an instance of a subclass of `float` without `__float__` gives its value, where MicroPython raises `TypeError`.
- `bytearray` of an instance of a subclass of `str` raises `TypeError` without an encoding, where MicroPython takes its bytes. Of a subclass of `list`, `tuple`, `set` or `dict` it takes all items, where MicroPython takes as many as `__len__` says.
- `reversed` of an instance of a subclass of `bytes` walks its bytes, where MicroPython raises `TypeError`.
- `in` walks an instance of a subclass of `int` or `float` with `__getitem__`, where MicroPython raises `TypeError`.
- `bytes` of an instance of a subclass of `int` makes that many zero bytes, where MicroPython raises `MemoryError`.
- A subclass of `zip`, `map`, `enumerate`, `reversed` or `filter` is printed as its base, where MicroPython prints the object of the class.
- A subclass of `IndexError` or `StopIteration` that `__getitem__` raises ends a walk.
- A `**` argument that is a mapping has a repeated key refused before `__getitem__` runs. A `bytes` key of a `**` argument is refused, where MicroPython takes it as a name.
- A key of a subclass of `str` that is stored in `globals()` is found by `globals()[...]` and not by the name, where MicroPython finds it both ways.
- A `__dir__` that is a static method is called, where MicroPython does not call it.
- In `f(*l, **m)`, a `keys` of `m` that changes the list `l` changes the arguments, where MicroPython has taken the items of `l` already.
- A `**` argument whose `__getitem__` is a property, or comes from `__getattr__`, raises `NotImplementedError`.
- `dir` of a class leaves out `__bases__`, and `dir` of a built-in type or module leaves out `__dict__`.
- `indices` of a slice raises `OverflowError` for a length from 2^31 up, and for -2^31, where MicroPython computes.
- `throw` of an exception class whose `__new__` returns `super().__new__(cls)` throws that instance, where MicroPython raises `TypeError`. A constructor that runs the generator it is thrown into moves it, where MicroPython raises `ValueError`.
- `dir` of a module with `__getattr__` or `__dir__` lists its globals, where MicroPython asks for every name it has interned.
- `dir` does not run properties, which MicroPython does. It leaves out `fromkeys`, `args`, `errno`, `value`, `start`, `stop` and `step` of a `range`, `itemsize` and what a `super` object reaches.
- `type` of a generator function is `function`, where MicroPython says `generator`.
- An instance of a `bool` subclass on the left of `==` or `!=` asks `__ne__` or `__eq__` of the right side with `True`, where MicroPython asks `__eq__` with 1. Some error texts name `bool` where MicroPython says `int`, and `divmod` names the base of the right side instead of its class.
- Not there: `help`, `ViperTypeError`, `__build_class__`, the `__dict__` of a built-in type, `type` as a base class and `generator.pend_throw`.
- `__len__` and `__bool__` that are static methods are not supported. A static method of an operator, such as `__neg__`, is called without the instance, where MicroPython passes it.

## Classes

A type value is a static object of the VM, a type of handles, or a class of the program (`class`). `class` and `type(name, bases, dict)` end in one function that makes the class.

**Blocks.** A class holds its name, the tuple of its bases, the dictionary of its namespace and its **order**. An instance holds its class, the dictionary of its attributes and, for a class with a built-in base, the value of that base. An instance of a class of an exception is different, see Exceptions.

**The order** is the list of classes that a look-up searches: the class, then the orders of its bases one after another, each class once, without `object`. This gives what MicroPython's search (depth first, left to right, not Python's MRO) gives, without recursion and without the repeated visits of a tree with shared bases. It is made with the class, because bases never change. All bases are checked first. A base that the order has already is skipped, as its whole order is there too. Each class keeps the position that it was last put at, so one look says whether it is in the order: it is if the order has it there. So one step reads at most 4,096 words of entries and positions for an order that fits, and at most 64 more for one that is refused, however the classes lie in the arena. The headers of the blocks that hold them are not counted.

**Look-up.** `class::lookup` searches the dictionaries of the order. That is at most 64 look-ups by name in one step, paid with fuel, and it calls no Python. A look-up in one dictionary also steps over the places of the keys that were deleted from it, which is bounded only by its size. Nothing is cached and no position is kept after it, so a class may change at any time, also while a call that followed a look-up runs.

**One door.** `ops::load` loads and `ops::store` stores and deletes, for instructions and frames alike. A load answers with a value and, for a method, what it is bound to, so calling a method makes no bound method, or with the call of Python that gives the value. `attribute.rs` has the rules for classes, instances and `super` objects, after `objtype.c`.
**A look-up that runs Python** does not run it itself. A load or store that needs a property, a descriptor, `__getattr__`, `__setattr__` or `__delattr__` answers with one call: the function and at most three arguments, taken from the classes and dictionaries in that step. Whoever asked starts a native frame for the call (`vm/access.rs`). The frame keeps these four values and nothing else: no dictionary, no entry and no place in an order. So the call may change the class, the instance or the descriptor in any way. The result of the call is the value of the load, or is dropped for a store, and nothing is looked up again. `getattr`, `hasattr`, `setattr`, `delattr`, `object.__setattr__` and `object.__delattr__` are such frames too, and `getattr` with a default and `hasattr` also catch an `AttributeError` that passes through them.

**`super`.** `super(C, x)` makes an object that keeps `C` and `x`. A look-up through it searches the order of `C` without `C`, then what every object has from `object`, and calls no Python: a property that it finds is not run, as in MicroPython. `super().f()` compiles to one instruction that looks up without making the object.

**Making a class.** A `__new__` in the new namespace that is a function becomes a `staticmethod`. Then a frame (`SET_NAMES`) collects the `__set_name__` calls into a list, three names a step, and only then runs them, one a step. So a call that changes the namespace changes no call.

**Operators.** For an operator with an instance on a side, `special::arithmetic` says who is asked, after `mp_binary_op` and `instance_binary_op` of MicroPython. The first row that applies decides. A method that is called runs in the frame `ARITHMETIC` (`vm::special`), and after `NotImplemented` the frame goes on with the rows below. A method is asked once.

| Order | Who | What happens |
|---|---|---|
| 1 | Left instance, in place | `__iadd__` or `__isub__` of its class. MicroPython has no other methods in place |
| 2 | Left instance with a built-in base, in place | The built-in type does the operator in place on the value of the base, before the plain method of the class. It goes on at row 5 |
| 3 | Left instance | The plain method of its class. Without a base, an operator in place is the plain one from here on |
| 4 | Left instance with a built-in base | Its value stands for it from here on |
| 5 | Built-in left operand that takes the right one | `str % x` takes the instance. A `str` or `bytes` times an `int` count, and `bytes` plus a buffer. A `tuple` plus a `tuple` or times a count. A `list` times a count, and `+=` of a `list` takes what it can walk. `+` and `+=` of a `bytearray` and `\|` and `\|=` of a `dict` never ask the right side |
| 6 | Right instance | The reflected method of its class, also for an operator in place, as `__radd__` for `+=` |
| 7 | Both | The built-in types, with the value of the base of the right instance. Without a base the operator is refused |

A built-in base in these rows is one whose type has binary operators in MicroPython. `map`, `filter`, `zip`, `enumerate` and `reversed` have none, so an instance of their subclass counts as one without a base, here and in comparisons. The other side gets the instance itself. `in` still walks the base.

A side without an instance skips the rows for it. Row 7 differs from MicroPython for the operators of this table: where MicroPython refuses a built-in left operand with a right operand that has a built-in base and no reflected method, as in `1 + x` or `x < y` with `x` an `int` and `y` of a subclass of `int`, ours takes the value of the base, as CPython does.

`divmod` asks `__divmod__` of the left operand only, as MicroPython has no reflected one, and then divides the values of the bases. `pow` with three arguments takes the values of the bases, so `pow(x, 3, 5)` with `x` of a subclass of `int` gives what CPython gives, where MicroPython raises `TypeError`. A unary operator, `abs` included, asks the method of the class and without it uses the value of the base.

**Special methods** are searched in the order only, not in the instance, as MicroPython does. `__next__` and `__getitem__` are the exception: MicroPython loads them like any attribute, so the instance and `__getattr__` can give them. Each operation on an instance asks for them at its own door (truth, equality, hash, length, iteration, item, operator, call). `__str__` and `__repr__` are asked for where a value is written: by `print`, `str`, `repr`, `%`, `format`, inside a container and by `compile` in `single` mode. A member that a class only inherits from its built-in base is not a special method of the class. Neither is one of a class after the base in the order, when the type of the base has the slot of MicroPython for that operation (`class::has_slot`). So a mixin after `list` does not say what `==` or `len` do.

**A door that needs one value** of a method starts the frame `SPECIAL` (`vm/special.rs`): items, `len`, `hash`, `bool`, truth and `in`. The frame calls the method and turns the result into what the door gives, such as the number of `__len__` or the truth of the result of `__bool__`, which is true only for `True`. A `__call__` is the function of the call itself and needs no frame.

**Truth** that a method says goes through the same frame. `and` and `or` give it the value too, so that the value stack gets no deeper than the compiler counted. A frame that compares containers asks `Operation::Truth` for what `==` gave.

**A comparison** of an instance is one of six frames, one for each operator. A frame asks the methods in the order of MicroPython and each step takes one result.

| Operator | Who is asked, until one does not give `NotImplemented` |
|---|---|
| `==` | `__eq__` of the left side, then of the right side |
| `!=` | `__ne__` and then `__eq__` of the left side, with the answer of `__eq__` turned round, then the same of the right side |
| `<`, `>`, `<=`, `>=` | `__lt__`, `__gt__`, `__le__` or `__ge__` of the left side only. The sides are never swapped |

For `==` and `!=`, a side with a built-in base and without the method asked for ends the search: the comparison starts again with the value of the base. A `!=` that does so at `__eq__` goes on as the opposite of `==`. When nothing answers, identity decides. A `True` or `False` on the left counts as 1 or 0, so only `__eq__` of the right side is asked, also for `!=`. Two cases differ from MicroPython. With a `bytearray` on the left it never asks the right side, and ours does. With a `True` or `False` on the right, after the methods of the left side gave `NotImplemented`, it asks `__eq__` of that side again with 1 or 0, and ours does not. An ordering without a method compares the values of the bases. It is refused when there is no base, or when the method gave `NotImplemented`.

**Iteration** of an instance with `__iter__`, `__getitem__` or `__next__` goes through an adapter, the block that `map` and `zip` use, so every loop and every function that walks a value takes it without a frame of its own. `for`, `iter`, `zip`, `map`, `filter` and `enumerate` call `__iter__` at once, the last four with the frame `START_ITERS`. The other users call it when they ask for the first item. `iter` gives what `__iter__` gave. A built-in base with an iterator comes before `__getitem__`. The `__getitem__` of a walk is taken when the walk begins, and `__next__` is looked up for each item. An adapter of `__getitem__` ends at `IndexError` or `StopIteration`, one of `__next__` at `StopIteration`.

**A built-in base** is an entry of the order like any class. A look-up that reaches it takes the methods of the type and binds them to the value of the base. A class has at most one. `super(C, x)` searches the order of `C` without `C`. The exception types are built-in bases, and so are `bool`, `bytearray`, `bytes`, `dict`, `enumerate`, `filter`, `float`, `frozenset`, `int`, `list`, `map`, `reversed`, `set`, `str`, `tuple` and `zip`. Another built-in type with a constructor raises `NotImplementedError`, among them `range` and `memoryview`, which MicroPython takes as bases. One without a constructor raises `TypeError`, as in MicroPython.

**The value of a built-in base** that is no exception is kept in the instance, as `subobj[0]` of MicroPython. The constructor of the base runs after `__init__` if `__init__` did not call the one of the base (`NATIVE_INIT`), with the arguments of the call. `class::native_part` gives that value, and each operation that reads a value by its kind asks it: the operators, subscript and indices, iteration, `len`, truth, comparison, `hash`, `print` and `str`, `*` and `**` in a call, the unbound methods of the type and the constructors of the built-in types (`takes_base`). It is never the instance itself, so the result of an operation is a plain value. A value that no one asked for its part is an object to it, and it raises `TypeError`.

## Exceptions

The built-in exception types are static types with MicroPython's hierarchy. A type has a `base`, and `exception::is_subclass` walks the bases for `except`.

**A class of an exception** is a class of the program with one of these types among its bases. Its instance is an exception block that also holds the class and the dictionary of its attributes, so raising, unwinding and the traceback are those of every exception. `except` with a class of the program looks in the order of the class of what was raised, and with a built-in type at the built-in base. The arguments are given when the instance is made. `__init__` of the built-in type, which `super().__init__` reaches, replaces them and marks the block, so that the construction does not set them again. A class without that call takes no keyword arguments. `args`, `value` and `errno` come from the built-in base and hide class attributes of later bases. `__str__` and `__repr__` of the classes are asked for by the frames that write values. The report of an uncaught exception runs no Python.

An exception is a block with its class, the tuple of its arguments and the numbers of an `Error`. Rust raises an `Error`, which is data: `Context::raise` keeps it in the VM and returns `Fault::Raise`. The next step makes the exception block, which can end in `NoSpace` and run again like any other. The block has no arguments yet. They are made from the numbers when a program reads `args`, so a message costs nothing while nobody looks at it. Text is MicroPython's at its normal level of detail.

`print` of an exception writes the text in pieces without allocating. An only argument that is an exception shows its own text, which is a loop and not a recursion. One step follows 128 links of such a chain. A longer chain, a text of more than 1,024 bytes, a message with a name of more than 128 bytes and a value that only a frame can write go to the frame `WRITE_STR`, which writes `str` in pieces. `__init__` called again can close a chain to a ring, as `super().__init__(self)` does. After 4,096 links, ring or not, the text ends in `RuntimeError: maximum recursion depth exceeded`, and the report stops its line there.

**`NotImplementedError`** is what a part of the plan that does not exist yet raises, with the text `not supported yet (RS13)` and the task that adds it. It is not an `AttributeError` or a `TypeError`, so `except` for those and `hasattr` do not take a missing method for a value that cannot do something. It is a `RuntimeError` and an `Exception`, so a program that catches everything does catch it.

A note for RS13: a bound method gives the `__name__` of its function.

**Tracebacks.** Before a frame looks for a handler, the exception notes the file, the line and the function, except where `END_FINALLY` or a bare `raise` passes it on. The entries are in a second block, at most 32, the innermost first. Frames further out are left out. Without memory for more, an entry is left out too. The `MemoryError` of the start has room for 8 entries from the start and never gets more. `e.__traceback__ = None` empties the list.

**The report.** After `Failed`, `Vm::print_exception` writes the traceback and the message as MicroPython's `mp_obj_print_exception` does. Before each piece it tells the host what the piece is (`Host::report_part`): a new frame, the file or line of it, the class, the message or a word of the report, so that a host can keep the facts of a failure without reading the text. It writes piece by piece until its fuel is used up and allocates nothing. A value in the arguments that only a frame can write, such as a list, shows as `...`. It runs no Python, so it does not use the `__str__` or `__repr__` of a class of the program, where MicroPython calls them: the report of such an exception shows its arguments, and an instance among the arguments shows as `...`.

**From outside.** `Vm::raise` takes an exception type. As in MicroPython, the VM takes it in Python code only at a branch: at `JUMP`, the conditional jumps and `UNWIND_JUMP`, and never between the steps of one instruction. So it cannot come between an `__enter__` and its handler, or between the end of a body and its cleanup. MicroPython raises just after the jump, here it is just before, so the handlers around the jump get it. It is not taken at `POP_EXCEPT_JUMP`, where MicroPython takes it too: just before that jump the handler of a finished `try` body still counts, and a rollback could undo work that is done. A body that ends in a loop, a conditional expression or an `if` with `else` still has a jump behind its last statement, as in MicroPython. Every loop of `compile.c` has one of the jumps above, so each can be stopped. `yield from` over an iterator of a container repeats inside one instruction and takes nothing, because each item goes to a consumer that is stopped by itself: a `for` loop with its jump, a native frame with its count, or one `next` or `send` call, which gives one item. A chain of `yield from` only hands the item on. A native frame such as `list()` has no instructions. It counts the items that it asks for and takes the exception at every 1,024th, from a built-in iterator or a generator. A native frame that asks for a frame for a nested value counts too, in one counter for the whole VM, so a short nested `==` can be what takes a pending exception. MicroPython's `list`, `sum`, `any` and `all` take none, so a short one behaves as there: an `__enter__` or a `finally` that uses one is not cut off. Over a long iterator it differs, because here the exception can end the built-in. A consumer has to count or to have a jump. An iterator of a built-in counts the items that its own frame asks for, so a `filter` that drops every item of a long `range` can be stopped. A `LONG_JOB` or `TEXT_JOB`, the frame of a long operator, takes the exception between any two of its steps, also inside an `__exit__` or a `finally` that has a long operator. So does the frame of `%` or `format` once one of its steps has used all its work; a short one takes none. What the fields of a `format` have called by then stays done, which with RS13 can be a `__str__` of the program. Code without a branch runs on to the next one or to its end, and recursion without one ends at the stack limit. A program can catch what is raised, also in a loop, so a host that must stop a program drops the `Vm`. The wait of the frame on top ends at once: the exception is raised in that frame, its `with` and `finally` blocks run, and `deliver` then answers `false` for it. A wait below a running call ends only when the exception reaches its frame.

The `KeyboardInterrupt` is made at the start with room for 8 traceback entries, which are emptied before each use, so it needs no memory. Another type needs memory and becomes `MemoryError` without it.

## Built-in types and functions

They are `static` tables: a type (`object::Type`) has its name, a table of methods, and optional functions for operators (`bool` and `len` are unary operators), item access, iteration, attributes, printing, hashing and construction. A static object is an immediate value with an index into `object::OBJECTS`, so it needs no memory and no collection. Only the exception types have a base type so far.

`ops.rs` is the one place that decides what an operation on a type does. It finds the type of the operand and calls the type's function, which answers with a value, "call me again" or "not mine". An operation that a later task adds to a type answers `Error::NotImplemented` and not a `TypeError`, so that nobody takes it for Python's behaviour. A function that will have to call Python (classes, RS13) gets a fault of its own, which the loop handles like `NoSpace`: it makes the call and runs the instruction again with the outcome. So the signatures stay.

The slots are all there now: operators, items, iteration, attributes to read, to store and to delete, printing, hashing and construction. `ops::callee` says what a call of a value reaches, so a new kind of callable does not change the VM. A method that MicroPython has and that is not written yet is listed in its type, and answers `NotImplemented`. A method taken from its type checks its first argument as MicroPython does.

An iterator is a container and a position. A `for` loop keeps them in its four slots as 0, the container, the position and `NULL`. `GET_ITER` makes an iterator object of the two, which keeps its own position.

The functions of numbers are in `number_builtins.rs` and `vm/number_stepped.rs`. A built-in function is either **simple** or **stepped**. A simple one is `fn(&mut Context, &[Value]) -> Result<Value, Fault>`. It must be short for any input, must not need Python, and gets its arguments as a slice of the value stack. A stepped one is a native frame. The `Context` has the heap, the names, the fuel counter and the host. The host is `&mut dyn Host`. It offers output, a clock and random numbers for the built-in modules, and other crates reach their own type through `Any`.
