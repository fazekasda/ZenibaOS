# Contributing to ZenibaOS

ZenibaOS targets the Pimoroni Tufty 2350 first. The [project brief](docs/project-brief.md) records accepted behavior and the [prototype plan](docs/prototype-plan.md) describes the first two-process experiment.

## Development environment

Use Nix with `nix-command` and `flakes` enabled. The flake exposes a Linux development shell, a Tufty firmware package and artifact checks. Both the shell and the package use the locked Pico SDK, Arm compiler and Rust toolchain. Cargo targets the Cortex-M33 hard-float ABI used by the SDK.

From the repository root, build and inspect the default package:

```sh
nix build
nix develop -c picotool info -a result/zenibaos.uf2
nix flake check
```

The flake also packages the stock Tufty 3.1.1 firmware as `tufty2350-reference`. `nix flake check` builds it and audits it against the published release and the ZenibaOS image. The [reference build notes](docs/reference-build.md) describe its inputs, outputs and update procedure. Do not publish reference images.

For incremental work, enter the shell and build into a local directory:

```sh
nix develop
cmake -S firmware -B build/tufty -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build/tufty
```

CMake builds the Rust static library through Cargo, links it with the board adapter and emits ELF and UF2 files in the build directory. The ELF retains symbols for debugging. Use `nix fmt -- flake.nix` for Nix code and `cargo fmt --manifest-path firmware/Cargo.toml` inside the shell for Rust.

The supervisor state machine is device-independent and has host unit tests. Run them without a badge:

```sh
nix develop -c cargo test --manifest-path firmware/Cargo.toml
```

`nix flake check` also runs them as the `supervisor-tests` check.

The board services for the lifecycle experiment have their own bench image and host tests. `nix build .#tufty2350-boardtest` builds the image, and `nix flake check` runs the `board-services-tests` and `tufty2350-boardtest` checks. The [board services notes](docs/board-services.md) list the interfaces, the hardware they claim and the bench steps.

Host-side test tools live under `tools/`. The [paced HTTPS transfer fixture](docs/paced-transfer-fixture.md) serves the controlled download for the lifecycle experiment. `nix flake check` runs its tests.

## Sending a change

1. Create a topic branch from the current `main`. Describe the problem in an issue or pull request. For hardware-specific behavior, include the board model and the firmware revision.
2. Keep changes scoped to the feature or fix. Add or update tests that exercise the behavior. Update public docs when a build command, hardware assumption or user-visible interface changes.
3. Stage new sources before running Nix commands in a Git checkout. Run `nix flake check` and review the diff. To update a pinned input intentionally, use `nix flake update <input>`, review `flake.lock` and rerun the build.
4. Give each commit a short imperative subject. In the pull request, explain the behavior, include the verification commands and identify any on-device tests. Report the exact image and observations for hardware tests.
5. Keep build outputs, private settings and local agent notes out of commits. Use the issue tracker for reproducible bugs and feature proposals. If including logs, remove Wi-Fi credentials and personal device data.

Original contributions are covered by the project's [Apache License 2.0](LICENSE). Preserve third-party license notices when bringing code or assets into the project.
