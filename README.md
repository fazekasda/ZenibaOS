# ZenibaOS

ZenibaOS is an experimental Rust firmware project for the Pimoroni Tufty 2350. Its goal is to run a Python foreground app and an independent wireless worker, with apps and assets installed over USB mass storage. Badger 2350 and Blinky 2350 are later targets.

The current build is a bring-up image. The Pico SDK initializes a rear LED and calls a Rust entry point that blinks it once per second. The Python runtime, launcher, networking and app storage are planned features.

## Build for Tufty

On Linux with Nix flakes enabled:

```sh
nix build
nix flake check
```

The build produces `result/zenibaos.uf2` and `result/zenibaos.elf`. Enter the pinned development environment with `nix develop`. Building and inspecting the image requires no connected badge.

`nix build .#tufty2350-reference` rebuilds the stock Pimoroni 3.1.1 firmware from pinned sources for comparison. See [the reference build](docs/reference-build.md).

`nix build .#tufty2350-p04-experiment` builds that firmware with threaded MicroPython, the Rust supervisor and a two-core dispatch experiment. See [threaded VM and protected dispatch](docs/threaded-vm.md).

`nix build .#tufty2350-p05-experiment` builds the same firmware with per-instance packages, module caches and operations, and a loader experiment. See [per-instance loader and teardown](docs/instance-loader.md).

`nix build .#tufty2350-boardtest` builds a bench image for the display, button, RTC and PSRAM drivers. See [board services](docs/board-services.md).

`nix build .#tufty2350-s02-storage` builds the lifecycle candidate with the V1 flash layout and the flash service that coordinates every erase and program. See [flash layout and flash service](docs/storage.md).

`nix build .#tufty2350-s03-volumes` adds the read-write public volume, the atomically saved boot selection and the firmware-resident storage recovery. See [public volume and private defaults](docs/volumes.md).

`nix build .#tufty2350-s06-netconfig` adds the saved Wi-Fi configuration: the USB-editable `wifi.json`, its boot reader, the save API and the explicit reconnect. See [saved network configuration](docs/network-config.md).

`nix build .#tufty2350-u01-launcher` combines package discovery, USB disk mode and the Wi-Fi settings with the firmware launcher: the boot order for the saved worker and foreground, the app list and the on-screen recovery. See [launcher, boot and recovery](docs/launcher.md).

## Documentation

- [Contribution and development guide](CONTRIBUTING.md)
- [Project brief and decisions](docs/project-brief.md)
- [V1 architecture](docs/architecture.md)
- [Supervisor and adapter contract](docs/supervisor.md)
- [Threaded VM and protected dispatch](docs/threaded-vm.md)
- [Per-instance loader and teardown](docs/instance-loader.md)
- [Service discovery and IPC](docs/ipc.md)
- [Public volume and private defaults](docs/volumes.md)
- [Saved network configuration](docs/network-config.md)
- [Launcher, boot and recovery](docs/launcher.md)
- [V1 implementation tasks and acceptance gates](docs/v1-implementation-plan.md)
- [Architecture research](docs/architecture-research.md)
- [First Tufty prototype plan](docs/prototype-plan.md)
- [Hardware reference](docs/hardware.md)
- [Tufty 3.1.1 reference build](docs/reference-build.md)
- [Board services for the Tufty experiment](docs/board-services.md)
- [Rust and Zig research](docs/language.md)
- [User runtimes, IPC and USB storage](docs/runtime-storage.md)

Original ZenibaOS code and documentation are licensed under the [Apache License 2.0](LICENSE).
