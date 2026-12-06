{
  description = "Rust firmware development for Pimoroni Badgeware";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
    rust-overlay.url = "github:oxalica/rust-overlay";
    rust-overlay.inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs =
    { nixpkgs, rust-overlay, ... }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      perSystem = nixpkgs.lib.genAttrs systems;
      project = perSystem (
        system:
        let
          pkgs = import nixpkgs {
            inherit system;
            overlays = [ rust-overlay.overlays.default ];
          };
          rust = pkgs.rust-bin.stable."1.94.0".minimal.override {
            extensions = [ "rustfmt" ];
            targets = [
              # LED bring-up image, hard-float ABI.
              "thumbv8m.main-none-eabihf"
              # Threaded MicroPython experiment, soft-float ABI like the vendor
              # build. See docs/threaded-vm.md.
              "thumbv8m.main-none-eabi"
            ];
          };
          tools = with pkgs; [
            rust
            cmake
            ninja
            gcc-arm-embedded
            picotool
            python3
          ];
          # Host-side test tools. Kept out of the firmware derivation so they
          # do not change its inputs.
          hostTools = with pkgs; [ openssl ];
          sdk = pkgs.pico-sdk.override { withSubmodules = true; };
          sdkPath = "${sdk}/lib/pico-sdk";
          firmware = pkgs.stdenvNoCC.mkDerivation {
            pname = "zenibaos-tufty2350";
            version = "0.1.0-dev";
            src = ./firmware;
            nativeBuildInputs = tools;
            PICO_SDK_PATH = sdkPath;
            dontStrip = true;
            dontPatchELF = true;
            postInstall = ''
              install -Dm444 ${./LICENSE} "$out/share/licenses/zenibaos/LICENSE"
              install -Dm444 "$PICO_SDK_PATH/LICENSE.TXT" "$out/share/licenses/pico-sdk/LICENSE"
            '';
            # Let the Pico SDK select all target tools, including the archiver.
            configurePhase = ''
              runHook preConfigure
              cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$out"
              cd build
              runHook postConfigure
            '';
          };
          reference = import ./reference/tufty2350 { inherit pkgs; };
          experiment = import ./experiment/tufty2350 { inherit pkgs rust reference; };
          # Task P02. A separate bench image. The default package stays the LED build.
          boardServices = import ./experiment/board-services { inherit pkgs reference; };
          # Task P07. The P04 image plus the network service.
          networkService = import ./experiment/network-service { inherit pkgs experiment; };
        in
        {
          inherit
            pkgs
            rust
            firmware
            reference
            experiment
            boardServices
            networkService
            ;
          shell = pkgs.mkShellNoCC {
            packages = tools ++ hostTools;
            PICO_SDK_PATH = sdkPath;
          };
        }
      );
    in
    {
      packages = perSystem (system: {
        default = project.${system}.firmware;
        tufty2350 = project.${system}.firmware;
        tufty2350-reference = project.${system}.reference;
        tufty2350-p04-experiment = project.${system}.experiment;
        tufty2350-boardtest = project.${system}.boardServices.firmware;
        tufty2350-p07-experiment = project.${system}.networkService.image;
      });
      devShells = perSystem (system: {
        default = project.${system}.shell;
      });
      formatter = perSystem (system: project.${system}.pkgs.nixfmt);
      checks = perSystem (
        system:
        let
          inherit (project.${system})
            pkgs
            rust
            firmware
            reference
            experiment
            boardServices
            networkService
            ;
        in
        {
          board-services-tests = boardServices.hostTests;
          network-service-tests = networkService.hostTests;
          tufty2350-p07-experiment = networkService.check;
          tufty2350-boardtest = boardServices.check;
          # Host unit tests for the device-independent supervisor. A separate
          # native build, so the firmware package and its inputs are unchanged.
          supervisor-tests = pkgs.stdenv.mkDerivation {
            name = "check-supervisor-tests";
            src = ./firmware;
            nativeBuildInputs = [ rust ];
            dontConfigure = true;
            buildPhase = ''
              runHook preBuild
              export CARGO_HOME="$TMPDIR/cargo-home"
              if ! cargo test --offline --locked --target-dir "$TMPDIR/target" > test-log 2>&1; then
                cat test-log
                exit 1
              fi
              cat test-log
              grep -Eq '^test result: ok\. [1-9][0-9]* passed; 0 failed' test-log
              runHook postBuild
            '';
            installPhase = ''
              mkdir "$out"
              cp test-log "$out/"
            '';
          };
          # The C header and the host build of the Rust supervisor, driven
          # from C the way the runtime adapter drives it, plus the adapter's
          # MicroPython-independent parts: the core 0 relay with a simulated
          # worker and clock, and the collector's safepoint decisions.
          runtime-host-abi = pkgs.stdenv.mkDerivation {
            name = "check-runtime-host-abi";
            src = ./firmware;
            nativeBuildInputs = [ rust ];
            dontConfigure = true;
            buildPhase = ''
              runHook preBuild
              export CARGO_HOME="$TMPDIR/cargo-home"
              cargo build --offline --locked --release --features vm --target-dir "$TMPDIR/target"
              lib="$TMPDIR/target/release/libzenibaos.a"
              cflags="-std=c11 -Wall -Wextra -Werror -Iruntime"
              $CC $cflags runtime/tests/host_supervisor.c "$lib" -Wl,--gc-sections -o host_supervisor
              $CC $cflags runtime/tests/host_relay.c runtime/zeniba_relay.c "$lib" -Wl,--gc-sections -o host_relay
              $CC $cflags runtime/tests/host_safepoint.c -o host_safepoint
              for t in host_supervisor host_relay host_safepoint; do
                ./$t | tee -a test-log
              done
              test "$(grep -c ': ok$' test-log)" -eq 3
              runHook postBuild
            '';
            installPhase = ''
              mkdir "$out"
              cp test-log "$out/"
            '';
          };
          tufty2350-p04-experiment =
            pkgs.runCommand "check-tufty2350-p04-experiment"
              {
                nativeBuildInputs = [
                  pkgs.picotool
                  pkgs.gcc-arm-embedded
                  pkgs.python3
                ];
              }
              ''
                python3 -I ${./experiment/tufty2350/audit.py} \
                  --experiment ${experiment} \
                  --reference ${reference} \
                  --out "$out"
              '';
          tufty2350 = pkgs.runCommand "check-tufty2350" { nativeBuildInputs = [ pkgs.picotool ]; } ''
            picotool info -a ${firmware}/zenibaos.elf > elf-info
            picotool info -a ${firmware}/zenibaos.uf2 > uf2-info
            for info in elf-info uf2-info; do
              grep -Eq '^ name: +ZenibaOS$' "$info"
              grep -Eq '^ target chip: +RP2350$' "$info"
              grep -Eq '^ pico_board: +zeniba_tufty2350$' "$info"
            done
            mkdir "$out"
            cp *-info "$out/"
          '';
          # Host verification for the P06 paced HTTPS fixture. Runs on loopback
          # with throwaway certificates generated inside the build sandbox.
          paced-fixture =
            pkgs.runCommand "check-paced-fixture"
              {
                nativeBuildInputs = with pkgs; [
                  python3
                  openssl
                ];
                PYTHONDONTWRITEBYTECODE = 1;
              }
              ''
                status=0
                python3 -m unittest discover -s ${./tools/paced-fixture} -v > test-log 2>&1 || status=$?
                cat test-log
                [ "$status" -eq 0 ]
                mkdir "$out"
                cp test-log "$out/"
              '';
          tufty2350-reference =
            pkgs.runCommand "check-tufty2350-reference"
              {
                nativeBuildInputs = [
                  pkgs.picotool
                  pkgs.gcc-arm-embedded
                  pkgs.python3
                ];
              }
              ''
                python3 -I ${./reference/tufty2350/audit.py} \
                  --reference ${reference} \
                  --release ${reference.sources.release-uf2} \
                  --led ${firmware} \
                  --vendor-header ${reference.buildRoot}/tufty2350/board/pimoroni_tufty2350.h \
                  --vendor-cmake ${reference.buildRoot}/tufty2350/board/mpconfigboard.cmake \
                  --led-header ${./firmware/boards/zeniba_tufty2350.h} \
                  --out "$out"
              '';
        }
      );
    };
}
