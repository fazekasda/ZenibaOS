# ZenibaOS P08 lifecycle gate (task P08): one integrated candidate image.
#
# image:     the P07 image (P04 threaded runtime, P05 loader and operation
#            table, P07 network service) with the P02 board services linked
#            in as `_zeniba_board` in place of the vendor `st7789` module, a
#            boot.py that no longer imports badgeware, and the P08 experiment
#            as main.py. Everything P04 and P07 build or patch is reused.
# hostTests: the timeline checks and the correlator, and the P08 worker,
#            clock and button packages driven through the network service's
#            operation-handle path against the P06 fixture on loopback.
# check:     artifact audit of the image against the P07 image.
#
# docs/lifecycle-gate.md describes the image, the provisioning and the bench
# procedure.
{
  pkgs,
  networkService,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
  p07 = networkService.image;

  boardSrc = fs.toSource {
    root = ../board-services;
    fileset = fs.unions [
      ../board-services/include
      ../board-services/src
    ];
  };
  cSrc = fs.toSource {
    root = ./c;
    fileset = fs.unions [
      ./c/micropython.cmake
      ./c/modzeniba_board.c
    ];
  };

  modules = [
    ./zeniba_p08.py
    ./zeniba_p08_apps.py
    ./zeniba_p08_trace.py
    ../tufty2350/zeniba_p05.py
  ];

  image = p07.overrideAttrs (old: {
    pname = "tufty2350-zeniba-p08-lifecycle";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-p08";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-p08";
    objectSeed = p07.objects;

    passthru = old.passthru // {
      inherit boardSrc cSrc;
      p07 = p07;
    };

    # Runs after the P04 and P07 edits, so every check and patch they make
    # still applies.
    postUnpack = old.postUnpack + ''

      # ZenibaOS P08: rename the image.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS P07 experiment)"|"Pimoroni Tufty 2350 (ZenibaOS P08 lifecycle)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS P08 lifecycle' $board/mpconfigboard.h

      # The P02 board services own the panel, its PIO1 state machine, its
      # DMA channel and pins. The vendor st7789 module claims the same and
      # reserves a 300 KiB framebuffer, so it goes.
      substituteInPlace $board/usermodules.cmake \
        --replace-fail 'include(modules/c/st7789/micropython)' '# ZenibaOS P08: vendor st7789 removed, _zeniba_board drives the panel'
      ! grep -q '^include(modules/c/st7789' $board/usermodules.cmake
      test -f tufty2350/modules/c/st7789/st7789_parallel.pio
      cat >> $board/usermodules.cmake <<EOF

      # ZenibaOS P08: the P02 board services as _zeniba_board.
      set(ZENIBA_BOARD_SERVICES_DIR ${boardSrc})
      set(ZENIBA_TUFTY2350_DIR \''${CMAKE_CURRENT_LIST_DIR}/..)
      include(${cSrc}/micropython.cmake)
      EOF

      # The vendor boot.py imports badgeware, which constructs the st7789
      # display. Only that import differs from the replacement.
      need tufty2350/modules/common/boot.py 'import badgeware  # noqa: F401'
      install -m644 ${./boot.py} tufty2350/modules/common/boot.py

      ${lib.concatMapStringsSep "\n" (
        m: "install -Dm644 ${m} tufty2350/modules/zeniba/${baseNameOf m}"
      ) modules}
      install -m644 ${./main.py} tufty2350/modules/common/main.py
    '';

    installPhase = ''
      runHook preInstall
      b=build-tufty
      install -Dm444 $b/firmware.elf $out/zenibaos-p08-lifecycle.elf
      install -Dm444 $b/firmware.elf.map $out/zenibaos-p08-lifecycle.elf.map
      install -Dm444 $b/firmware.dis $out/zenibaos-p08-lifecycle.dis
      install -Dm444 $b/firmware.uf2 $out/zenibaos-p08-lifecycle.uf2
      install -Dm444 ${old.passthru.runtimeLib}/lib/libzenibaos.a $out/share/zenibaos/libzenibaos-${old.passthru.rustTarget}.a
      # The P07 image's notices. The board services add no third-party code.
      mkdir -p $out/share/licenses
      cp -R --no-preserve=mode ${p07}/share/licenses/. $out/share/licenses/
      runHook postInstall
    '';

    meta = old.meta // {
      description = "Tufty 2350 v3.1.1 firmware with the ZenibaOS runtime, loader, network and board services, P08 lifecycle gate";
    };
  });

  hostTests = pkgs.stdenv.mkDerivation {
    name = "lifecycle-host-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./audit.py
        ./bench.sh
        ./correlate.py
        ./test
        ./zeniba_p08_apps.py
        ./zeniba_p08_trace.py
        ../network-service/test/host_rig.py
        ../network-service/zeniba_net.py
        ../../tools/paced-fixture/fixture.py
      ];
    };
    PYTHONDONTWRITEBYTECODE = 1;
    dontConfigure = true;
    nativeBuildInputs = [
      pkgs.python3
      pkgs.openssl
    ];
    buildPhase = ''
      runHook preBuild
      cd experiment/lifecycle
      status=0
      python3 -m unittest discover -s test -v > test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
      cp -R evidence "$out/" 2>/dev/null || true
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-p08-lifecycle"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.gcc-arm-embedded
          pkgs.python3
        ];
      }
      ''
        python3 -I ${./audit.py} --image ${image} --p07 ${p07} \
          --p07-audit ${../network-service/audit.py} --out "$out"
      '';
in
{
  inherit image hostTests check;
}
