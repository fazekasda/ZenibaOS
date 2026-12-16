# Native networking experiment

This directory holds the ZenibaOS native networking experiment, described in
the network implementation plan (`docs/network-implementation-plan.md`) and
the network design (`docs/network-design.md`). The experiment has a
separate image and audit. The crate check builds the opt-in Rust code
without any image.

## What the image is

`nix build .#tufty2350-netnative` builds the V1 candidate image under a
separate name. The build renames the board string to
`Pimoroni Tufty 2350 (ZenibaOS netnative)` and the version string to
`bw-1.29.0-gc-zenibaos-netnative`, and installs the artifacts as
`zenibaos-netnative.*`. The frozen sources are the candidate's, byte for
byte: the image is the rename and nothing else until N04 and later rows add
the native stack. The default package stays the V1 candidate, and the
experiment stays disabled outside this image.

## Checks

| Command | What it proves |
| --- | --- |
| `nix build .#checks.x86_64-linux.tufty2350-netnative` | The image audit: distinct identity, the V1 flash layout on both images, V1 digest stability and the size the rename leaves. |
| `nix build .#checks.x86_64-linux.netnative-abi` | The image ABI: the image carries the runtime library for its recorded target, every runtime export is defined, and the ELF header and attributes prove Arm and the soft-float ABI. |
| `nix build .#checks.x86_64-linux.netnative-crate` | The opt-in crate: the Rust host tests pass with native networking enabled, the crate builds for Arm, and the C and Rust ABI layouts match on the host and Arm. |
| `nix build .#checks.x86_64-linux.netnative-host-tests` | The host runner: the fixtures in `test/native` pass on their own unix port, and each mutant fails as expected. |

The image audit (`audit.py`) compares this image with the V1 candidate it
derives from, without rewriting either image:

* **Identity**: picotool names the netnative version string in the UF2 and
  no V1 string; the netnative ELF carries the netnative board name and not
  the candidate's, and the candidate keeps its own.
* **Layout**: `layout.py` accepts both images' ELF and UF2 pairs against
  the V1 flash layout, and the netnative firmware use is no larger than
  the candidate's.
* **V1 digest stability**: the candidate UF2 still digests to the value
  the current-build table of `docs/v1-qualification.md` records, so the
  frozen sources keep building the qualified image. The netnative digest
  differs, and the netnative image is only smaller: the rename shrinks
  identity strings, and the audit bounds the shrink. Both digests and
  sizes are recorded. A change to the frozen sources changes the
  candidate digest and is a V1 change to review here, not a netnative one.
* **Size**: the netnative ELF is no larger than the candidate's and at
  most 24 bytes smaller, the identity strings' share.

The ABI check (`netnative-abi` in `default.nix`) verifies the image
carries the Rust runtime library for its recorded target, byte for byte
and with every export defined, and that the ELF header and attributes
match the candidate's: Arm, EABI v5 and the soft-float ABI like the
vendor port.

The crate check (`netnative-crate`) needs no firmware image, so an edit to
the network sources does not rebuild one for it. It uses the pinned Rust
toolchain offline to run host tests with `net_native` and build a release
archive with `vm,net_native` for `thumbv8m.main-none-eabi`. Both builds must include `src/net/abi.rs` in
Cargo's dependency files. The archive stays in the build directory.
The V1 runtime and `supervisor-tests` cover builds with the feature off.
See `result/report.txt` after running either check.

CI routes the image audit with the other `tufty2350*` image audits and the
ABI, crate and host test checks with the host checks; see
[`ci/default.nix`](../../ci/default.nix).
The audit stores only short text and digests, never the image.

## ABI layout probes

The crate check also runs `test/abi/check.sh`. The script compiles
`test/abi/layout.c` as C11 and C++11, and `test/abi/layout.rs` as Rust, for
the host and for soft-float Arm. Each probe emits the record sizes,
alignment, field offsets and constant values its compiler computed. The
check fails unless all six outputs are byte-identical. To run the script
alone:

```sh
nix develop -c bash experiment/netnative/test/abi/check.sh
```

The probes cover only what they list. A new record or constant in
`net_abi.h` and `abi.rs` must be added to both probes.

## Host tests

The `netnative-host-tests` check runs `test/native/run.py` on the
`netnative` entry of [`experiment/unix-ports.nix`](../unix-ports.nix). No
other check uses that port, so a change to its variant leaves the V1 checks
alone. It has no socket, TLS or thread module. It links the `_netfake` C
module from `test/native/usermod/netfake` and is built with
AddressSanitizer and UndefinedBehaviorSanitizer, so a memory error or
undefined behaviour in native code ends the run with status 1. To run the
suite alone:

```sh
port=$(nix build --no-link --print-out-paths --impure --expr '
  let f = builtins.getFlake (toString ./.);
      pkgs = f.inputs.nixpkgs.legacyPackages.x86_64-linux;
  in (import ./experiment/unix-ports.nix {
    inherit pkgs;
    reference = import ./reference/tufty2350 { inherit pkgs; };
  }).netnative')
nix develop -c python3 experiment/netnative/test/native/run.py --upy "$port/bin/micropython"
```

Each fixture runs in its own directory, which holds only the fixture and
`harness.py`. It passes if it exits with status 0 and its last line is
`<name>: ok`. To add one, put its file beside `smoke.py`, call `check()` for
each assertion and `finish()` last, and add its name to `FIXTURES` and at
least one row to `MUTANTS` in `run.py`. Then update the expected names and
mutant count in `hostTests` in `default.nix`.

Two fixtures run so far:

- `smoke.py` checks the port and its isolation.
- `fake.py` checks the fake clock and port in `netfake.c` (N05b). The clock
  is a u32 millisecond counter that moves only when a test advances or sets
  it, and wraps at 2^32. The port is two 64-byte rings: the device writes
  and reads, the test plays the peer. A full ring accepts a partial write,
  and `fail_next(err)` makes the next device operation raise `OSError(err)`.
  `netfake.c` has no MicroPython dependency, so later C rows can link it.

Five mutants plant a defect into the C fake itself through
`_netfake.defect(n)`: a saturating clock, a lost byte and an overcounted
write fail fixture checks; a write past the ring buffer and an undefined
shift are stopped by the sanitizers. Registering the N01 and N02 fixtures is
the remaining part of N05 (N05c).

## Hardware gates

None yet. This row is host-only: no badge is needed and none was flashed.
The first netnative behavior that needs a badge arrives with a later row
and its own explicit request.
