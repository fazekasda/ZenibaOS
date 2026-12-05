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
            targets = [ "thumbv8m.main-none-eabihf" ];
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
        in
        {
          inherit pkgs firmware;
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
      });
      devShells = perSystem (system: {
        default = project.${system}.shell;
      });
      formatter = perSystem (system: project.${system}.pkgs.nixfmt);
      checks = perSystem (
        system:
        let
          inherit (project.${system}) pkgs firmware;
        in
        {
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
        }
      );
    };
}
