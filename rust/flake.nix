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
    in
    {
      devShells = nixpkgs.lib.genAttrs systems (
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
        in
        {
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
        }
      );
    };
}
