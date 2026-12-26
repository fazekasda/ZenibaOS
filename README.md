# ZenibaOS

ZenibaOS is an experimental Rust firmware project for the Pimoroni Tufty 2350. Its goal is to run a Python foreground app and an independent wireless worker, with apps and assets installed over USB mass storage. Badger 2350 and Blinky 2350 are later targets.

The default build is the V1 candidate, the last of the series of images built on the pinned Tufty 3.1.1 MicroPython build. It adds a Rust supervisor for one foreground app and one worker, per-app module caches, HTTPS for workers, a firmware launcher, USB disk mode for installing apps, saved Wi-Fi settings and on-screen recovery. The LED bring-up image, in which the Pico SDK initializes a rear LED and calls a Rust entry point that blinks it once per second, stays available as `tufty2350` and `tufty2350-led`. Retail badges have run the candidate in bench sessions 1 to 3. [V1 qualification](docs/v1-qualification.md) identifies the current build and lists the open hardware gates.

## Build for Tufty

On Linux with Nix flakes enabled:

```sh
nix build
nix flake check
```

The build produces the V1 candidate as `result/zenibaos-v1-candidate.uf2` and `result/zenibaos-v1-candidate.elf`. Enter the pinned development environment with `nix develop`. Building and inspecting the image requires no connected badge.

`nix build .#tufty2350` or `.#tufty2350-led` builds the LED bring-up image as `result/zenibaos.uf2`. To write apps for the candidate, start with the [app author guide](docs/author-guide.md). `nix run .#sim` runs the candidate on an [emulated badge](tools/sim/README.md#run-a-badge).

Each V1 task has its own image. S03 builds on S02; S04, S05 and S06 each build on S03; U01 builds on S05; U02, U03 and U04 each add one extension to U01; the candidate also builds on U01 and carries every extension:

| Package | Adds | Notes |
| --- | --- | --- |
| `tufty2350-reference` | The stock Pimoroni 3.1.1 firmware, rebuilt from pinned sources | [Reference build](docs/reference-build.md) |
| `tufty2350-p04-experiment` | Threaded MicroPython, the Rust supervisor and two-core dispatch | [Threaded VM](docs/threaded-vm.md) |
| `tufty2350-p05-experiment` | Per-instance packages, module caches and operations | [Loader](docs/instance-loader.md) |
| `tufty2350-boardtest` | A bench image for the display, buttons, RTC and PSRAM | [Board services](docs/board-services.md) |
| `tufty2350-p07-experiment` | Wi-Fi and HTTPS transfers owned by workers | [Network service](docs/network-service.md) |
| `tufty2350-p08-lifecycle` | The lifecycle gate: board services, network and both slots together | [Lifecycle gate](docs/lifecycle-gate.md) |
| `tufty2350-s02-storage` | The V1 flash layout and the flash service | [Storage](docs/storage.md) |
| `tufty2350-s03-volumes` | The public volume, the saved boot selection and storage recovery | [Volumes](docs/volumes.md) |
| `tufty2350-s04-packages` | Package discovery and bounded assets | [Packages](docs/packages.md) |
| `tufty2350-s05-usbdisk` | Exclusive USB disk mode | [USB disk mode](docs/usb-disk.md) |
| `tufty2350-s06-netconfig` | The saved Wi-Fi configuration | [Network configuration](docs/network-config.md) |
| `tufty2350-u01-launcher` | The firmware launcher, boot order and recovery screens | [Launcher](docs/launcher.md) |
| `tufty2350-u02-procman` | The process manager and pause on Home | [Process manager](docs/process-manager.md) |
| `tufty2350-u03-settings` | The Settings menu (display, boot apps, clock) and the file browser | [Settings and files](docs/settings-files.md) |
| `tufty2350-u04-refapps` | The worker network facade, screen off and sleep | [Reference apps](docs/reference-apps.md) |
| `tufty2350-v1-candidate` | All of the above in one image | [V1 qualification](docs/v1-qualification.md) |
| `tufty2350-ctf` | The one image for the [Model Citizens CTF](docs/ctf.md): native networking with an HTTP server, the badge's own hotspot, saved settings and scores, and the mailbox. An experiment outside V1. | [Install and play](docs/ctf-install.md) |

## Documentation

- [Contribution and development guide](CONTRIBUTING.md)
- [App author guide](docs/author-guide.md)
- [V1 qualification](docs/v1-qualification.md) and [V1 bench procedure](docs/v1-bench.md)
- [Project brief and decisions](docs/project-brief.md)
- [V1 architecture](docs/architecture.md)
- [V1 implementation tasks and acceptance gates](docs/v1-implementation-plan.md)
- [Supervisor and adapter contract](docs/supervisor.md)
- [Threaded VM and protected dispatch](docs/threaded-vm.md)
- [Per-instance loader and teardown](docs/instance-loader.md)
- [Service discovery and IPC](docs/ipc.md)
- [Network service and worker events](docs/network-service.md)
- [Post-V1 native networking research](docs/network-research.md), [design](docs/network-design.md) and [implementation plan](docs/network-implementation-plan.md)
- [Native networking reference](docs/network-native-reference.md), [station RC1 H01 report](docs/evidence/station-rc1-h01-report.md) and [deferred full-image qualification](docs/network-full-qualification.md)
- [Wi-Fi scan](docs/wifi-scan.md)
- [Paced HTTPS transfer fixture](docs/paced-transfer-fixture.md)
- [Retail lifecycle gate](docs/lifecycle-gate.md)
- [Flash layout and flash service](docs/storage.md)
- [File access from two cores](docs/file-access.md)
- [Public volume and private defaults](docs/volumes.md)
- [App packages and assets](docs/packages.md)
- [Exclusive USB disk mode](docs/usb-disk.md)
- [Saved network configuration](docs/network-config.md)
- [Launcher, boot and recovery](docs/launcher.md)
- [Process manager and Home](docs/process-manager.md)
- [Console design of the firmware screens](docs/console-design.md)
- [Settings and file browser](docs/settings-files.md)
- [Display settings and device preferences](docs/display-settings.md)
- [Reference apps and power states](docs/reference-apps.md)
- [Model Citizens badge app](docs/citizen-app.md) and its [proposal](docs/40c3-badge.md)
- [Model Citizens CTF design](docs/ctf.md) and its [interfaces and tasks](docs/ctf-interfaces.md)
- [CTF phone rounds](docs/ctf-rounds.md) and the [phone page](docs/ctf-page.md) that plays them
- [Install and play the CTF](docs/ctf-install.md), the [rehearsal](docs/ctf-rehearsal.md) and [the hour before the event](docs/ctf-event-hour.md)
- [CTF settings and score store](docs/ctf-store.md) and the [visitors' mailbox](docs/ctf-mailbox.md)
- [CTF networking image](docs/ctf-network.md) and its [access point](docs/ctf-radio.md)
- [CTF worker](docs/ctf-worker.md) and its [web server](docs/ctf-web.md) for the badge's own network
- [CTF live rounds](docs/ctf-live-rounds.md)
- [Stability and performance of the CTF](docs/ctf-stability-performance.md)
- [CTF Controls](docs/ctf-controls.md)
- [CTF in Citizen](docs/ctf-citizen.md)
- [Board services for the Tufty experiment](docs/board-services.md)
- [Tufty 3.1.1 reference build](docs/reference-build.md)
- [Hardware reference](docs/hardware.md)
- [Architecture research](docs/architecture-research.md)
- [First Tufty prototype plan](docs/prototype-plan.md)
- [Rust and Zig research](docs/language.md)
- [User runtimes, IPC and USB storage](docs/runtime-storage.md)

Original ZenibaOS code and documentation are licensed under the [Apache License 2.0](LICENSE).
