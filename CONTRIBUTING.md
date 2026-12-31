# Contributing to ZenibaOS

ZenibaOS targets the Pimoroni Tufty 2350 first. The [project brief](docs/project-brief.md) records accepted behavior and the [prototype plan](docs/prototype-plan.md) describes the first two-process experiment.

## Development environment

Use Nix with `nix-command` and `flakes` enabled. The flake exposes a Linux development shell, the Tufty firmware packages and artifact checks. The default package is the V1 candidate; the LED bring-up image is `tufty2350`, also aliased as `tufty2350-led`. Both the shell and the packages use the locked Pico SDK, Arm compiler and Rust toolchain. Cargo targets the Cortex-M33 hard-float ABI for the LED image and the soft-float ABI for the MicroPython experiment.

From the repository root, build and inspect the default package:

```sh
nix build
nix develop -c picotool info -a result/zenibaos-v1-candidate.uf2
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

The threaded MicroPython experiment links the supervisor into the reference build through the C adapter in `firmware/runtime`. Its Rust library uses the soft-float `thumbv8m.main-none-eabi` target, and `cargo build --release --features vm --target thumbv8m.main-none-eabi` builds it inside the shell. The Nix package is the supported way to build the whole image:

```sh
nix build .#tufty2350-p04-experiment
nix build .#checks.x86_64-linux.tufty2350-p04-experiment
nix build .#checks.x86_64-linux.runtime-host-abi
```

The [threaded VM notes](docs/threaded-vm.md) describe the checks and the bench procedure.

The per-instance loader runs in the same runtime. Its experiment image and host tests build with:

```sh
nix build .#tufty2350-p05-experiment
nix build .#checks.x86_64-linux.tufty2350-p05-experiment
nix build .#checks.x86_64-linux.runtime-host-loader
```

`runtime-host-loader` runs on a build of the MicroPython unix port from the pinned source with every import routed through the loader. The [loader notes](docs/instance-loader.md) describe the interfaces and the bench procedure. The same build runs the guest IPC module, and `runtime-host-abi` runs its table against the supervisor. The [IPC notes](docs/ipc.md) are the author reference.

The board services for the lifecycle experiment have their own bench image and host tests. `nix build .#tufty2350-boardtest` builds the image, and `nix flake check` runs the `board-services-tests` and `tufty2350-boardtest` checks. The [board services notes](docs/board-services.md) list the interfaces, the hardware they claim and the bench steps.

The network service (task P07) extends the P04 image with HTTPS transfers for workers. `nix build .#tufty2350-p07-experiment` builds it, and `nix flake check` runs the `network-service-tests` and `tufty2350-p07-experiment` checks. Wi-Fi credentials and trust anchors for the bench stay on the badge and out of the repository. The [network service notes](docs/network-service.md) describe the contract, the provisioning file and the bench steps. The same image carries the non-blocking Wi-Fi scan (task SET05) in `_zeniba_net`, with its host test `host_scan` in `network-service-tests`; the [Wi-Fi scan notes](docs/wifi-scan.md) describe the interface and the radio sequence for callers.

The lifecycle gate (task P08) integrates the P02 board services into the P07 image as one candidate. `nix build .#tufty2350-p08-lifecycle` builds it, and `nix flake check` runs the `lifecycle-tests` and `tufty2350-p08-lifecycle` checks. The [lifecycle gate notes](docs/lifecycle-gate.md) describe the scenarios, the provisioning, the bench procedure and how to correlate the badge's trace with the fixture's log.

The flash layout and flash service (task S02) extend the P08 image. `nix build .#tufty2350-s02-storage` builds it and fails if the image or any UF2 block leaves its partition. `nix flake check` runs the `storage-tests` and `tufty2350-s02-storage` checks. The [storage notes](docs/storage.md) describe the layout, the service interface for later storage tasks and the bench procedure.

Package discovery and bounded assets (task S04) extend the S03 image. `nix build .#tufty2350-s04-packages` builds it, and `nix flake check` runs the `packages-host-tests` and `tufty2350-s04-packages` checks. The [package notes](docs/packages.md) are the reference for app authors and describe the interface the launcher and settings use.

Exclusive USB disk mode (task S05) extends the S03 image. `nix build .#tufty2350-s05-usbdisk` builds it, and `nix flake check` runs the `usbdisk-host-tests`, `usbdisk-boot-tests` and `tufty2350-s05-usbdisk` checks. The boot tests need no badge: they drive the pinned TinyUSB MSC driver and the host's own FAT tools (mtools, dosfstools) against the image's code. The [USB disk mode notes](docs/usb-disk.md) describe the gestures, the ownership rules, the interfaces for U01, S04 and S06, and the bench steps.

The saved network configuration (task S06) extends the S03 image with one patch to the pinned FAT driver. `nix build .#tufty2350-s06-netconfig` builds it, and `nix flake check` runs the `netconfig-tests` and `tufty2350-s06-netconfig` checks. The host tests use synthetic network names and keys only; never put real ones in a test, log or report. The [network configuration notes](docs/network-config.md) describe the file, the API for U01, U03 and U04, and the tests.

The launcher, boot order and recovery screens (task U01) combine S04, S05 and S06 into one image. `nix build .#tufty2350-u01-launcher` builds it, and `nix flake check` runs the `launcher-host-tests` and `tufty2350-u01-launcher` checks. The host tests drive the shell against the host build of the Rust supervisor and the P05 loader. The [launcher notes](docs/launcher.md) describe the boot, the screens, the runtime change and the integration points for U02 to U05.

The launcher icons (task GH01) are `experiment/launcher/zeniba_icons.py`, frozen into the U01 image, and the `assets/icon.bin` files under `apps/`. Both are generated from `tools/launcher_icons/art.py` by `nix develop -c python3 tools/launcher_icons/icon.py build`. `nix build .#checks.x86_64-linux.launcher-icon-tests` checks the converter, the generated files and the loader. The [launcher icon notes](docs/launcher-icons.md) are the reference.

The process manager (task U02), the settings and file browser (task U03) and the reference apps with screen off and sleep (task U04) are shell extensions: frozen modules that the U01 shell attaches without changing `zeniba_shell.py`. Each has its own image and checks, `nix build .#tufty2350-u02-procman`, `.#tufty2350-u03-settings` and `.#tufty2350-u04-refapps`, and `nix flake check` runs `procman-host-tests`, `setup-host-tests`, `refapps-host-tests` and the three image audits. Their notes are [process manager and Home](docs/process-manager.md), [settings and file browser](docs/settings-files.md) and [reference apps and power states](docs/reference-apps.md). The reference apps themselves live under `apps/`, ready to copy to a badge.

The V1 candidate (task U05) freezes all five extensions into the U01 image. `nix build .#tufty2350-v1-candidate` builds it, and `nix flake check` runs `candidate-host-tests`, which walks the wearer workflow from install to repair with every extension attached, and the `tufty2350-v1-candidate` audit. The [V1 qualification](docs/v1-qualification.md) identifies the candidate and lists the open hardware gates, the [V1 bench procedure](docs/v1-bench.md) describes the deferred badge runs, and the [app author guide](docs/author-guide.md) is the reference for writing apps.
Rust panic recovery (K11) is part of the native network images, with a host register check and a test image that has a REPL fault injector. See the [panic recovery notes](docs/panic-recovery.md) for the build commands and bench procedure.

`nix build .#ui-preview` draws every firmware screen and the clock into PNG files, without a badge. The [console design notes](docs/console-design.md) describe the layout and how the preview is made. Build it after a change to a screen and look at the result.

The Settings menu and its Display page (task SET01) belong to the U03 image. `setup-display-tests` runs their fixture and mutants. A new settings page registers itself in the menu; [settings notes, "Adding a settings page"](docs/settings-files.md#adding-a-settings-page) is the contract, and the [display settings notes](docs/display-settings.md) describe the preference file that pages share.

The on-screen keyboard (task SET02) is a library for later screens, in `experiment/setup/zeniba_keyboard.py`. `setup-host-tests` runs its fixture and mutants after U03's, and `nix build .#keyboard-preview` draws its frames. The [keyboard notes](docs/keyboard.md) describe the keys, the API for callers and the tests.

The Wi-Fi settings page (task SET06) is the first page of the Settings menu and the keyboard's first user; both are frozen into the U03 image and the candidate. `setup-host-tests` runs its fixture and mutants before U03's, and `nix build .#keyboard-preview` also draws its frames. The [Wi-Fi settings notes](docs/wifi-settings.md) describe the page, the join flow and what still needs a badge.

The Power page, the rear lights and automatic brightness (task SET07) are a settings page in `experiment/setup/zeniba_power_page.py`, frozen into the U03 image and the candidate. `setup-host-tests` runs their fixture and mutants after the keyboard's, and `candidate-host-tests` checks them beside U04's Screen off and Sleep. The [power settings notes](docs/power-settings.md) describe the page, the stored fields, the reset calls for later tasks and what still needs a badge.

The Date & time page (task SET09B) is a settings page in `experiment/setup/zeniba_time_page.py`, frozen into the U03 image and the candidate. It replaces Set clock, keeps the RTC in UTC, starts SET09A's SNTP query for Sync now and an opt-in daily auto sync, and hands the foreground a read-only `zeniba_time`. `setup-host-tests` runs its fixture and mutants after the Power page's, with the real `apps/clock`. The [date and time notes](docs/date-time.md) describe the page, the sync rules, what apps see and what still needs a badge.

The Profile page (task SET08) is a settings page in `experiment/setup/zeniba_profile.py`, frozen into the U03 image and the candidate. It keeps the wearer's name, organization, contact and device name on the badge, and gives apps a read-only `zeniba_wearer` snapshot only while the wearer shares it. `setup-host-tests` runs its fixture and mutants after the Date & time page's, and `candidate-host-tests` checks the snapshot over Sleep beside U02 and U04. The [profile notes](docs/profile.md) describe the page, the stored fields, the app API, the reset call for SET10 and what still needs a badge.

The System page (task SET10) is the last settings page, in `experiment/setup/zeniba_system.py`, frozen into the U03 image and the candidate. It shows the board, the image and its build, both volumes' free space and the network, clock and CA state. Its Reset display, Reset preferences and Forget all networks each ask first, check again on A and call the pages' own `reset(sh)` functions and SET03's `forget_all()`. `setup-host-tests` runs its fixture and mutants after the Profile page's, and `candidate-host-tests` checks all seven Settings rows and the resets with every extension attached. The [system page notes](docs/system-page.md) describe the page, what each reset keeps and what still needs a badge.

The native networking experiment (task N82) has its own images, `tufty2350-netnative` and the non-promotable `tufty2350-netnative-full`, and its reference apps under `experiment/netnative/examples`. The [native networking reference](docs/network-native-reference.md) is the compatibility matrix, the list of calls that no image provides, the build and test commands, the static memory figures and the rollback procedure. The netnative candidate image is not the default and has no HTTP server, WebSocket, mDNS, portal or walk-up feature.

The CTF image `tufty2350-ctf` is the native networking image with an HTTP server, the access point and two shell extensions from `experiment/ctf`. `zeniba_ctfstore.py` saves settings, scores and visitors' messages for the package `ctf`, and `zeniba_mailbox.py` lets the package `citizen` read the messages after a PIN. The V1 candidate does not change. `nix build .#tufty2350-ctf` builds the image and `nix build .#ctf-drive` the files for its USB drive. `nix flake check` runs `ctf-store-tests`, `ctf-image-tests` and the `tufty2350-ctf` audit. [Install and play](docs/ctf-install.md) is the page for the badge. The [CTF store notes](docs/ctf-store.md) and the [CTF mailbox notes](docs/ctf-mailbox.md) describe the modules, their power-cut tests and what still needs a badge.

### Reusing objects between images

Each Tufty image compiles only what differs from the image it extends. Its `objects` output holds the ccache results of its build, and the next image names them as `objectSeed`. A new image needs one line beside its version string, for example `objectSeed = u01.objects;`. Pick the image whose C sources and board header are closest: a new C name that MicroPython interns changes a generated header that half of the files include, and those are compiled again. An image that is built often in CI should have no seed if its parent is not needed there anyway: on a GitHub runner, a build without one took 1 min 24 s to 2 min 51 s alone, and up to 5 min 40 s beside another image build. S02, U01, the V1 candidate and `tufty2350-netnative` have none.

The build log ends with ccache's hit rate and the CPU time. `nix build .#<image>.uncached` builds the same image without any cache. The [reference build notes](docs/reference-build.md#shared-objects-between-images) explain the mechanism and its limits.

### Host test ports and runners

[`experiment/unix-ports.nix`](experiment/unix-ports.nix) builds every configuration of the pinned unix port that the host checks run on, each as one derivation that all its checks share. A check that needs another variant, patch or C module gets its own entry there. Do not change an entry that other checks use.

The fixture runners take `--jobs N` and run that many fixtures and mutants at once, each in its own process with its own copy of the modules. They print the results in the order of their tables. The derivations pass `NIX_BUILD_CORES`, so `nix build --cores N` sets the limit. A runner must give each run its own scratch files and ports, and a test that measures real time must stay reliable on a loaded machine or run alone.

### Adding a shell extension

A new launcher feature is a frozen module with an `attach(shell)` function, in its own `experiment/<dir>/`, with an image and an audit that follow `experiment/refapps/default.nix` and `experiment/refapps/audit.py`. Register rows, screens and hooks only through the interface in [launcher notes, "For later tasks"](docs/launcher.md#for-later-tasks), keep rows inside a reserved range, draw with [`zeniba_ui`](docs/console-design.md#drawing-a-screen), stop apps only through `stop_slot()`, `stop_package()` or `quiesce()`, and leave `zeniba_shell.py` unchanged. The host fixture runs through `experiment/launcher/test/run.py` with a mutants module, and every mutant must fail a check that names what it removed. A new module also needs its name in the shell's `EXTENSIONS` tuple, which changes the U01 contract: land that change on its own first, then add the module to `experiment/candidate/default.nix`, and its name to `EXTENSIONS` in `tools/sim/smoke.py`, or the smoke check fails.

`tufty2350-sim-smoke-v1-candidate` and `tufty2350-sim-smoke-netnative` boot those two images in an emulator, press buttons and check the screen. The [emulator notes](tools/sim/README.md#smoke-check) say what they cover and how to reproduce a failure. `nix run .#sim` runs an [emulated badge](tools/sim/README.md#run-a-badge) to try an image on your computer, in a [window](tools/sim/README.md#the-window) with the keyboard as its buttons; `tufty2350-sim-window-netnative` checks that window under Xvfb.

Host-side test tools live under `tools/`. The [paced HTTPS transfer fixture](docs/paced-transfer-fixture.md) serves the controlled download for the lifecycle experiment. `nix flake check` runs its tests.

## Continuous integration

`nix flake check` is the one command that runs everything locally. CI builds the same checks in 14 parallel jobs, and each job is a package you can build yourself, such as `nix build .#ci-native`:

| Job | Checks |
| --- | --- |
| `v1` | The V1 candidate and U02 to U04: audits and the emulator's smoke check |
| `native` | The audit, ABI check and link checks of the native image, its two test images and the port lock's test build |
| `full-ctf` | The audits and link check of the full native image and the CTF image |
| `sim-native` | The emulator checks of the native image, except USB/IP |
| `sim-usbip` | The USB/IP check of the native image |
| `sim-ctf` | The emulator's smoke check of the CTF image |
| `early-images` | The reference build, the board test and P04 to S02, with their audits |
| `storage-images` | S03 to S06, U01 and the LED image, with their audits, and every other new `tufty2350*` check |
| `host-settings` | `setup-host-tests`, the settings pages without Display, and `candidate-host-tests` |
| `host-shell` | The launcher and its other extensions: `launcher-*`, `procman-*`, `refapps-*` and `setup-display-tests` |
| `host-ctf` | The CTF app: `ctf-*` without `ctf-store-tests` |
| `host-transport` | Native networking: TCP, UDP, TLS, mDNS, and the HTTP, WebSocket, DNS and DHCP servers |
| `host-network` | The rest of `netnative-*` |
| `host-apps` | Everything else: the Model Citizens app, the CTF's store, storage, the runtime and the tools |

[`ci/groups.nix`](ci/groups.nix) has the rules. The longest prefix that a check's name starts with decides, and `host-apps` takes what no other rule names, so a new check needs no change to the workflow. Evaluation fails if a check is in no group or in two. If one job becomes much slower than the others, move a prefix there.

The host jobs took this long on 28 December 2026, in minutes. A job that reuses all its results takes under one.

| Job | After a change to the shell, three runs | Nothing reused, one run |
| --- | --- | --- |
| `host-settings` | 13.5, 21.3, 13.4 | 18.6 |
| `host-shell` | 15.7, 16.7, 18.4 | 15.5 |
| `host-ctf` | 14.8, 20.8, 20.9 | 24.2 |
| `host-apps` | 20.8, 17.5, 18.3 | 20.9 |
| `host-network` | 12.4, 13.6, 15.4 | 33.9 |
| `host-transport` | 0.5, 0.8, 0.4 | 22.2 |

**No image passes between jobs**, because none may leave a runner. Each job builds the images that its checks read, and some are built in several jobs. An emulator check that no rule names runs in `sim-native`.

**A host check must not need a firmware image.** One image takes minutes to build, and many of the older ones need the images before them. Take what the check needs from the sources that the image is built from. If it must read the finished image, name it `tufty2350-…`. It then runs in one of the first eight jobs. Give it a rule for the job that builds this image anyway. `ci/test_groups.py` fails if a host group depends on an image. It also checks that every group has a job, and that a job builds no image but those that `ci/groups.nix` lists for it.

The job `evaluate` runs that test and evaluates all flake outputs for both systems without building them. The last job, `all-checks`, says whether the run is good. It fails if any other job failed or is missing. It passes if a change to only `rust/` skipped them, or if a [rule](#which-groups-a-run-has) left out a group. It also fails if two jobs built different images under one name, or if a job that builds images reports no digests. A digest is a stored result, so each job also hashes the images that are on its runner and fails if one differs from its report. Only `tufty2350-reference-with-filesystem.uf2` is left out, because its bytes depend on the machine.

To see what a run costs without stored results, start one by hand. It reuses and saves no results of our own checks. Nix still takes tools from its configured caches, and the text reports are still uploaded. `groups` limits it to some jobs, and its last job is then called `some-checks`:

```sh
gh workflow run check.yml --ref my-branch -f fresh=true
gh workflow run check.yml --ref my-branch -f fresh=true -f groups='sim-native sim-usbip'
```

### Which groups a run has

The job `scope` runs [`ci/scope.py`](ci/scope.py), which holds the list of the groups and these rules:

| Event | `sim-usbip` | `sim-ctf` |
| --- | --- | --- |
| Pull request | Unless no changed file can reach the check | No |
| Push to `main` | Yes | No |
| By hand | Yes, or what `groups` names | Yes, or what `groups` names |
| [At night](#at-night) | Yes, without stored results | Yes, without stored results |

All other groups always run. A pull request or a push that changes only the all-Rust experiment builds nothing at all, also no `sim-usbip`.

**A pull request runs `sim-usbip` unless every changed file is known not to matter.** The script has three lists. `USB` always runs the check. `NOT_READ` names files that the check does not read. `ci/test_groups.py` proves that: it changes all of them, and the derivation of the check stays the same. `OTHER` is short and was judged by a person: an app that the check does not install, and some host tests whose sources lie beside the firmware. No file of the image is in it, not even networking or a settings page, because the check boots the whole shell, opens pages and stops the network service. A file in no list runs the check, and so does a Nix file, a change in `ci/` and a diff that cannot be read. So mostly texts, host tests, bench tools and the CTF's apps leave it out. `ci/test_scope.py` fails if an entry of a list matches no file any more. It does not notice that one file of a listed folder is gone. To ask about a file:

```sh
ci/scope.py why tools/hwbench/hwbench.py experiment/launcher/zeniba_shell.py
```

**A push to `main` runs it**, unless only the all-Rust experiment changed. Nobody waits for that run, and a mistake in the lists then shows after the merge, with the commit that caused it. If the image and the check did not change, the stored result is used again.

**`all-checks` decides for itself.** It works out the changed files and the rules again and compares that with what `scope` said and with the reports. It fails if a group is missing, has no report or was left out against the rules. If it cannot read the changes, nothing may be left out.

**`sim-ctf` runs at night only**, since 31 December 2026. The switch is the line `CTF_AT_NIGHT = True` in `ci/scope.py`. `False` takes the check out of the nightly run and puts it back into pull requests and pushes to `main`. The tests cover both positions. A pull request that changes the CTF image or its apps can start the check by hand with `groups`.

### At night

[`nightly.yml`](.github/workflows/nightly.yml) runs every night on `main`, at 01:23 UTC or later. It has three parts:

- **`sim-usbip` and `sim-ctf`.** No stored result is restored, so the checks run also when nothing changed.
- **`sweep`**, the [full power cut sweep](tools/sim/README.md#power-cuts). It does not run if its latest run with the same image, script and emulator passed. The memory is a small text in the Actions cache, under the hash of the sweep's derivation. Each run that sweeps adds one entry before the build and one with the result, and the newest one counts. Only the report of the whole sweep is a pass. GitHub deletes an entry that nobody read for 7 days. Without an entry the sweep runs again.
- **`report`**, which opens an issue for each part that did not pass. It has the commit, the links and the end of the log. While that issue is open, a later failure of the same part adds a comment. After you closed it, the next failure opens a new one. A time limit, a cancelled job and a failure before the check count too. You may change the title, but keep the first two lines of the text, which are not visible on the page. If GitHub's API fails three times, the job `report` is red, and a red run may have no issue.

Nothing repeats a failed check. To start a run by hand, also to run the sweep again after a pass:

```sh
gh workflow run nightly.yml --ref main
gh workflow run nightly.yml --ref main -f sweep=true
```

A run on another branch opens no issue. If GitHub starts no run at all, nobody is told. GitHub can leave out a planned run when it is busy, and it stops the schedule of a public repository after 60 days without activity.

### When the workflow runs

The workflow `check.yml` runs for pull requests, for pushes to `main` and on manual dispatch. A push to a branch without a pull request starts nothing. A new push to a pull request cancels the run it replaces.

A separate workflow, [`sim-repeat.yml`](.github/workflows/sim-repeat.yml), is started only by hand and [repeats the emulator checks](tools/sim/README.md#repeat-the-checks) on one commit.

CI keeps the text output of each check between runs. Nix does not rebuild a check whose output it already has, so a change to the documentation builds no image, and a change to one host test repeats that test. After a failure, the checks that passed are kept too. A run on `main` takes over the results of the pull request it merged if the branch is in this repository. For a pull request from a fork it builds again, and the runs of such a pull request reuse nothing.

A successful run has one report artifact per job for 14 days, such as `report-native`. It holds the audit reports or test logs. A job that builds images adds `SHA256SUMS` with the digests of their UF2 files, and the summary of the run lists the digests of all images. To compare your build with CI, build for example `.#ci-native` and compare `result/SHA256SUMS` with that list. The line for `tufty2350-reference-with-filesystem.uf2` may differ between machines, see the [reference build notes](docs/reference-build.md#how-the-build-works). A job that fails uploads no report, so read its log. The `ci-results-*` artifacts of a pull request are the stored results that `main` takes over.

The repository is public, and so are its artifacts and caches. Images that contain PicoVector must not get into either of them, and neither may their ELF, map, disassembly or object files. [`ci/results.sh`](ci/results.sh) refuses to store a path that is not a report by name and by evaluation, a report that depends on any other path, a link to any other path, a binary file and a report over 2 MiB. `ci/results.sh self-test` checks those refusals. The script cannot recognise encoded content or a short excerpt, so a check must not write disassembly, object code or vendor source to its output. A report keeps only the file names listed in `ci/default.nix` and names the rest in `omitted.txt`. Give the output of a new check a `.txt` or `.log` name if CI should keep it. Keep it well under the 2 MiB: `run.py` saves caught mutants' logs in brief, and the settings and candidate host tests fail when their output passes 1 MiB ([launcher notes](docs/launcher.md)).

## The all-Rust experiment

`rust/` is a Cargo workspace of its own with its own flake, toolchain and lock files. V1 does not use it, and `nix build` and `nix flake check` do not build it. One script checks it, on x86_64 or AArch64 Linux:

```sh
rust/check quick zeniba-core   # format and clippy of one crate
rust/check test                # unit tests on this computer
rust/check full                # everything: tests, the image link and the audits
```

It runs no image. `rust/suite` runs MicroPython's test suite, and `rust/boot-check` boots the image in the emulator. The check uses 4 jobs at low priority and takes the lock `~/.cache/zeniba-heavy.lock`, or the file named by `ZENIBA_HEAVY_LOCK`. A full check writes flash use, static SRAM use and build times to `rust/target/report/report.txt`. CI runs it and the suite in [`rust.yml`](.github/workflows/rust.yml), and the boot check in [`rust-boot.yml`](.github/workflows/rust-boot.yml). It skips the long jobs of `check.yml` for a change to nothing but `rust/` and those workflows. It uses no Actions cache: one entry was about 400 MB and saved 45 seconds a run ([E26](docs/emulator-implementation-plan.md#after-the-station-rc)). See [rust/README.md](rust/README.md).

## Sending a change

1. Create a topic branch from the current `main`. Describe the problem in an issue or pull request. For hardware-specific behavior, include the board model and the firmware revision.
2. Keep changes scoped to the feature or fix. Add or update tests that exercise the behavior. Update public docs when a build command, hardware assumption or user-visible interface changes.
3. Stage new sources before running Nix commands in a Git checkout. Run `nix flake check` and review the diff. To update a pinned input intentionally, use `nix flake update <input>`, review `flake.lock` and rerun the build.
4. Give each commit a short imperative subject. In the pull request, explain the behavior, include the verification commands and identify any on-device tests. Report the exact image and observations for hardware tests.
5. Keep build outputs, private settings and local agent notes out of commits. Use the issue tracker for reproducible bugs and feature proposals. If including logs, remove Wi-Fi credentials and personal device data.

Original contributions are covered by the project's [Apache License 2.0](LICENSE). Preserve third-party license notices when bringing code or assets into the project.
