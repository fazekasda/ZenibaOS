# The all-Rust experiment

A second badge image in which all our code on the RP2350 is Rust. The [plan](../docs/rust-port-plan.md) describes it. V1 does not use anything in this folder.

```sh
rust/check quick zeniba-core   # while writing: format and clippy of one crate
rust/check test                # unit tests of all crates, or of `test CRATE [FILTER]`
rust/check full                # before a push: everything, tests, image link, audits
```

The script needs Nix with flakes and a Git checkout. It enters the shell of `flake.nix` itself. It builds with 4 jobs at low priority and waits while another checkout builds.

## Boot check

```sh
rust/boot-check                           # boot the image in the emulator and check it
rust/boot-check --keep /tmp/boot          # keep the flash files, pictures and logs
rust/boot-check --fault wrong-reference   # plant a wrong expected picture: must fail
rust/boot-check m1                         # the times of milestone M1, about 20 min, not in CI
```

It boots the image from a flash file in the emulator of [`tools/sim`](../tools/sim/README.md), in bubblewrap, on a computer that allows user namespaces. It checks the serial log, the test picture, a notice over it, the buttons and both volumes, and boots a second time from the same flash. A second image with a panic after 5 s shows the restart and the page of the fault; the Cargo feature `plant` of `zeniba-image` makes it. The expected screens are drawn by `zeniba-ui` on the computer. See [`boot/check.py`](boot/check.py).

The check says nothing about timing, and the emulator is not the badge.

The unit tests run on the computer. Write them in the pure crates. The image runs in the emulator, not on a badge.

| Path | Holds |
| --- | --- |
| `crates/` | The workspace. The plan says what each crate is for |
| `crates/zeniba-host/` | Runs one script in the VM with the arguments of the Unix program of MicroPython |
| `suite`, `suite.d/` | The MicroPython test suite against `zeniba-host`, and the lists of tests that do not pass |
| `boot-check`, `boot/` | The boot check |
| `apps/` | The test apps `hello` and `ticker`, the first examples for authors |
| `crates/zeniba-image/memory.x` | Memory map and the limits for flash and static SRAM |
| `audit/` | The [audits](audit/README.md) |
| `target/report/` | Report and link map of the last full check |

The image is at `target/thumbv8m.main-none-eabihf/release/zeniba-image`.

## MicroPython's test suite

```sh
rust/suite basics float micropython unicode import misc cmdline
```

It builds `zeniba-host`, the stock MicroPython and `mpy-cross` of the pinned revision (`nix develop rust#suite`), and calls `tests/run-tests.py`, so `zeniba-host` compiles each test itself; `rust/suite --via-mpy` lets `mpy-cross` do it, to compare. Neither stock tool goes into an image. The reference is the Unix port at the badge's feature level with 32-bit floats and no `complex`. Its output is the expected one where a test has no `.exp` file, and it also answers the runner's feature checks, so a `# requires:` line never skips a test because our VM lacks something.

`suite.d/never.txt` and `suite.d/waiting.txt` name the tests that do not pass, each with a reason. A run fails for a failing test on neither list, for a listed test that passes, and for a panic or a corrupt VM also in a listed test. Keep the lists sorted, with one test a line. After a change that moves tests, take the result of a fresh run.

A float test can also differ for one more reason: `mpy-cross` folds float constants in double precision, and the reference in 32 bits. `mpy-cross` sets its float type without `#ifndef`, so a build flag cannot change it.

A test that skips itself counts as failed unless the reference skips it too.

`zeniba-host` compiles a source file itself. `-X compiler=mpy-cross` takes `mpy-cross` instead, at the path in `MICROPY_MPYCROSS`. Only `mpy-cross` takes an optimisation level (`-O`). `-X write-mpy=FILE` writes the image that runs. Its arena has 2 MiB, the plan's foreground arena, and `-X heapsize` changes it. The value stack has 1,024 slots and the frame table 128 entries. It has no REPL yet. `-m` takes neither `-X compiler=mpy-cross` nor `-X write-mpy`. `sys.path` comes from `MICROPYPATH`, where `~/` at the start of an entry is the home folder. With `-m`, an exit with an instance of a subclass of `int` gives the status 1, where the Unix program gives its value. It does not handle `SIGINT`: Ctrl-C ends it, also during a sleep, and the program gets no `KeyboardInterrupt`.
