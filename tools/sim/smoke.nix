# SPDX-License-Identifier: Apache-2.0
# The emulator's smoke check (task E05): boots the real images, presses buttons
# and compares the screen with our own drawing of it. See README.md, "Smoke
# check". The outputs hold text only; no flash file or picture is stored.
{
  pkgs,
  candidate, # experiment/candidate: the shell's host sources and unix port
  port,
  images, # name -> firmware package
}:
let
  inherit (pkgs) lib;
  emulator = (import ./. { inherit pkgs; }).package;
  board = lib.fileset.toSource {
    root = ../../experiment/board-services;
    fileset = lib.fileset.unions (
      map (f: ../../experiment/board-services + "/${f}") [
        "include"
        "src/clockface.c"
        "src/frame.c"
        "src/time.c"
      ]
    );
  };
  apps = pkgs.linkFarm "sim-smoke-apps" { clock = ../../apps/clock; };

  # The expected screens: our shell's draw calls, replayed through the badge's
  # font and panel conversion.
  screens = pkgs.stdenv.mkDerivation {
    name = "sim-smoke-screens";
    src = candidate.hostSource;
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      ${candidate.stage}
      $CC -std=c11 -Wall -Wextra -Werror -I${board}/include ${../../experiment/candidate/preview/replay.c} \
        ${board}/src/clockface.c ${board}/src/frame.c ${board}/src/time.c -o replay
      cp ${./smoke_screens.py} experiment/candidate/test/smoke_screens.py
      (cd experiment/candidate/test
        MICROPYPATH=.frozen:$PWD/../../launcher/test ${port}/bin/micropython \
          -X heapsize=96M smoke_screens.py "$src" "$fakes" "$PWD/../../volumes/test" ${apps}) > log 2>&1 \
        || { tail -n 40 log; exit 1; }
      grep -qx 'smoke_screens: ok' log
      mkdir ppm
      grep '^SHOT' log | ./replay ppm
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp ppm/*.ppm "$out/"
    '';
  };

  # Only what the runner imports, where mkflash.py expects it.
  runner = lib.fileset.toSource {
    root = ../..;
    fileset = lib.fileset.unions [
      ./smoke.py
      ./mkflash.py
      ../../experiment/storage/layout.py
    ];
  };

  arguments = name: image: reproduce: [
    "--name"
    name
    "--emulator"
    (lib.getExe emulator)
    "--board"
    "${./tufty.yaml}"
    "--uf2"
    "${image}/zenibaos-${name}.uf2"
    "--apps"
    "${apps}"
    "--layout"
    "${../../firmware/storage/zeniba_layout.h}"
    "--screens"
    "${screens}"
    "--reproduce"
    reproduce
  ];
  tools = with pkgs; [
    python3
    dosfstools
    mtools
  ];
in
{
  inherit screens;

  checks = lib.mapAttrs' (
    name: image:
    lib.nameValuePair "tufty2350-sim-smoke-${name}" (
      pkgs.runCommand "check-tufty2350-sim-smoke-${name}"
        {
          nativeBuildInputs = tools;
          PYTHONDONTWRITEBYTECODE = 1;
        }
        ''
          mkdir "$out"
          python3 ${runner}/tools/sim/smoke.py ${
            lib.escapeShellArgs (
              arguments name image "nix run .#sim-smoke -- ${name} --keep /tmp/sim-smoke/${name}"
            )
          } --keep "$TMPDIR/run" --report "$out"
        ''
    )
  ) images;

  # The same runs outside the build, so that the flash file and the pictures
  # can be kept and looked at.
  app = pkgs.writeShellApplication {
    name = "sim-smoke";
    runtimeInputs = tools;
    text = ''
      export PYTHONDONTWRITEBYTECODE=1
      name=''${1:-}
      [ $# -eq 0 ] || shift
      case "$name" in
      ${lib.concatStrings (
        lib.mapAttrsToList (name: image: ''
          ${name}) exec python3 ${runner}/tools/sim/smoke.py ${
            lib.escapeShellArgs (
              arguments name image "nix run .#sim-smoke -- ${name} --keep /tmp/sim-smoke/${name}"
            )
          } --sandbox ${lib.getExe pkgs.bubblewrap} "$@" ;;
        '') images
      )}
      *) echo "usage: sim-smoke ${lib.concatStringsSep "|" (lib.attrNames images)} [--keep DIR] [--fault KIND]" >&2; exit 2 ;;
      esac
    '';
  };
}
