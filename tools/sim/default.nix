# The RP2350 emulator for the badge: a pinned rp2350sim with our patches. See
# README.md. No firmware derivation may depend on anything here.
{ pkgs }:
let
  inherit (pkgs) lib;

  common = {
    pname = "rp2350sim";
    version = "0-unstable-2026-12-17";
    src = pkgs.fetchFromGitHub {
      owner = "akhenakh";
      repo = "rp2350sim";
      rev = "1caf8014d22ab30d4ee0a10a3b568c9fd20d7938";
      hash = "sha256-UsB92e8al5VwL0BgZ/yikLXuRjE7NzrB7RBUyAHkE8w=";
    };
    patches = lib.filesystem.listFilesRecursive ./patches;
    vendorHash = "sha256-3EYvbEHPUUGgJ2HHqfEzYg0U9FsWPyPQdclN/4xnzZQ=";
    env = {
      CGO_ENABLED = 0;
      # go.work also lists the desktop UI, a module we do not build.
      GOWORK = "off";
    };
    meta.license = lib.licenses.asl20;
  };
in
{
  package = pkgs.buildGoModule (
    common
    // {
      subPackages = [ "cmd/rp2350sim" ];
      doCheck = false;
      postInstall = ''
        install -Dm444 LICENSE "$out/share/licenses/rp2350sim/LICENSE"
        install -Dm444 ${./tufty.yaml} "$out/share/rp2350sim/tufty.yaml"
      '';
      meta = common.meta // {
        mainProgram = "rp2350sim";
      };
    }
  );

  # The emulator's tests for the packages the patches touch. A derivation of its
  # own, so that building the emulator does not run them.
  tests = pkgs.buildGoModule (
    common
    // {
      name = "check-rp2350sim-tests";
      doCheck = false;
      buildPhase = ''
        runHook preBuild
        if ! go test -v -p "$NIX_BUILD_CORES" ./internal/m33/ ./internal/rp2350/ ./internal/devices/ ./internal/board/ \
            ./internal/automation/ ./internal/sim/ ./cmd/rp2350sim/ > test-log.txt 2>&1; then
          cat test-log.txt
          exit 1
        fi
        grep '^ok' test-log.txt
        go run ./cmd/rp2350sim -check-boards ${./tufty.yaml}
        runHook postBuild
      '';
      installPhase = ''
        install -Dm444 test-log.txt "$out/test-log.txt"
      '';
    }
  );
}
