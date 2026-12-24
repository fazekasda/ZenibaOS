# The all-Rust experiment

A second badge image in which all our code on the RP2350 is Rust. The [plan](../docs/rust-port-plan.md) describes it. V1 does not use anything in this folder.

```sh
rust/check quick zeniba-core   # while writing: format and clippy of one crate
rust/check full                # before a push: everything, image link, audits
```

The script needs Nix with flakes and a Git checkout. It enters the shell of `flake.nix` itself. It builds with 4 jobs at low priority and waits while another checkout builds.

For now everything is compiled and nothing is run. Write unit tests in the pure crates; `clippy` compiles them.

| Path | Holds |
| --- | --- |
| `crates/` | The workspace. The plan says what each crate is for |
| `crates/zeniba-image/memory.x` | Memory map and the limits for flash and static SRAM |
| `audit/` | The [audits](audit/README.md) |
| `target/report/` | Report and link map of the last full check |

The image is at `target/thumbv8m.main-none-eabihf/release/zeniba-image`.
