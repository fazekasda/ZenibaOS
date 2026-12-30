{
  description = "Toolchain for the all-Rust ZenibaOS experiment";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
    rust-overlay.url = "github:oxalica/rust-overlay";
    rust-overlay.inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs =
    {
      nixpkgs,
      rust-overlay,
      ...
    }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];

      # The stock tools that our VM is compared with, for this computer only.
      # They are C, so nothing of them goes into the image, and rust/check does
      # not build them. rust/suite does.
      stock =
        pkgs:
        let
          source = pkgs.fetchFromGitHub {
            owner = "micropython";
            repo = "micropython";
            rev = "1befe939e149fee32bcdafd8e0a85b7888320817";
            hash = "sha256-Sov8NFlOkMmGd6E+QhlHefxCKi00dleOp808snB/j7w=";
          };
          make =
            name: program: arguments:
            pkgs.stdenv.mkDerivation {
              inherit name;
              src = source;
              nativeBuildInputs = [ pkgs.python3 ];
              dontConfigure = true;
              enableParallelBuilding = true;
              # Keeps a make argument with spaces whole.
              __structuredAttrs = true;
              # The plugin only checks the C source, and needs the headers of GMP.
              makeFlags = [ "MICROPY_USE_COMPILER_PLUGIN=none" ] ++ arguments;
              installPhase = ''
                runHook preInstall
                install -Dm755 ${program} "$out/bin/${name}"
                runHook postInstall
              '';
            };
        in
        {
          inherit source;
          mpy-cross = make "mpy-cross" "mpy-cross/build/mpy-cross" [
            "-C"
            "mpy-cross"
            # A newer compiler than upstream's may warn about more.
            "CFLAGS_EXTRA=-Wno-error"
          ];
          # The Unix port at the badge's feature level, with 32-bit floats, no
          # complex and the badge's error texts. What needs a Git submodule is
          # off, and so are threads.
          micropython = make "micropython" "ports/unix/build-standard/micropython" [
            "-C"
            "ports/unix"
            "VARIANT=standard"
            "FROZEN_MANIFEST="
            "MICROPY_PY_BTREE=0"
            "MICROPY_PY_FFI=0"
            "MICROPY_PY_SSL=0"
            "MICROPY_PY_THREAD=0"
            "CFLAGS_EXTRA=${toString referenceFlags}"
          ];
        };
      referenceFlags = [
        "-Wno-error"
        "-DMICROPY_FLOAT_IMPL=MICROPY_FLOAT_IMPL_FLOAT"
        "-DMICROPY_PY_BUILTINS_COMPLEX=0"
        "-DMICROPY_ERROR_REPORTING=MICROPY_ERROR_REPORTING_NORMAL"
      ];

      shells =
        system:
        let
          pkgs = import nixpkgs {
            inherit system;
            overlays = [ rust-overlay.overlays.default ];
          };
          rust = pkgs.rust-bin.stable."1.101.0".minimal.override {
            extensions = [
              "clippy"
              "rustfmt"
            ];
            targets = [ "thumbv8m.main-none-eabihf" ];
          };
          tools = stock pkgs;
        in
        rec {
          # A shell and nothing else: rust/check does the building with Cargo.
          default = pkgs.mkShell {
            packages = [
              rust
              pkgs.binutils
              pkgs.cargo-deny
              pkgs.jq
              # llvm-objdump reads the ARM code for audit/ramcode, llvm-mc makes
              # its planted case.
              pkgs.llvm
              pkgs.util-linux
            ];
          };
          # The shell of rust/boot-check: host tools for the flash file of the
          # emulator and its sandbox. Nothing of them goes into an image.
          boot = pkgs.mkShell {
            inputsFrom = [ default ];
            packages = [
              pkgs.bubblewrap
              pkgs.dosfstools
              pkgs.mtools
              pkgs.picotool
              pkgs.python3
            ];
          };
          # The shell of rust/suite, with the stock tools and their tests.
          suite = pkgs.mkShell {
            inputsFrom = [ default ];
            packages = [ pkgs.python3 ];
            MICROPYTHON_SOURCE = tools.source;
            MICROPY_MPYCROSS = "${tools.mpy-cross}/bin/mpy-cross";
            ZENIBA_REFERENCE = "${tools.micropython}/bin/micropython";
          };
        };
    in
    {
      packages = nixpkgs.lib.genAttrs systems (system: {
        inherit (stock nixpkgs.legacyPackages.${system}) mpy-cross micropython;
      });
      devShells = nixpkgs.lib.genAttrs systems shells;
    };
}
