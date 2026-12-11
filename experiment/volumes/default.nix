# ZenibaOS S03 public volume and private defaults (task S03).
#
# image:     the S02 storage image with the S03 boot path frozen in:
#              * _boot_fat.py mounts the private littlefs through
#                zeniba_storage exactly as S02 does, then the public FAT
#                read-write at /system through zeniba_volumes (retries,
#                never formats, a placeholder that refuses writes while it
#                is not mounted);
#              * zeniba_settings stores the boot selections atomically in
#                the private volume;
#              * zeniba_recovery is the firmware-resident storage recovery,
#                and main.py runs it instead of any app when the public
#                volume is unusable.
#            No C changes: the flash service, layout and port patches are
#            S02's. The build fails if the ELF or any UF2 block leaves its
#            partition.
# bootTests: the four S03 fixtures and twenty-one mutants on the pinned
#            unix port's VFS, FAT and littlefs, against the S02 fake
#            rp2.Flash with power-cut, transient-read and interrupt
#            injection; import_shadow.py runs on a build of the port with
#            the boot modules frozen in, as on the badge.
# check:     artifact audit of the image against S02.
#
# docs/volumes.md describes the behaviour, the interfaces and the tests.
{
  pkgs,
  storage,
  reference,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
  ports = import ../unix-ports.nix { inherit pkgs reference; };
  s02 = storage.image;
  layoutHeader = ../../firmware/storage/zeniba_layout.h;

  modules = [
    ./zeniba_volumes.py
    ./zeniba_settings.py
    ./zeniba_recovery.py
  ];

  image = s02.overrideAttrs (old: {
    pname = "tufty2350-zeniba-s03-volumes";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-s03";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-s03";
    objectSeed = s02.objects;

    passthru = old.passthru // {
      s02 = s02;
    };

    # Runs after the P04, P07, P08 and S02 edits.
    postUnpack = old.postUnpack + ''

      # ZenibaOS S03: rename the image.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS S02 storage)"|"Pimoroni Tufty 2350 (ZenibaOS S03 volumes)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS S03 volumes' $board/mpconfigboard.h

      # The boot mount and main.py. Replace only the files S02 and P08
      # installed, so a change upstream of S03 fails here instead of being
      # overwritten unseen.
      cmp tufty2350/modules/common/_boot_fat.py ${../storage/_boot_fat.py}
      install -m644 ${./_boot_fat.py} tufty2350/modules/common/_boot_fat.py
      cmp tufty2350/modules/common/main.py ${../lifecycle/main.py}
      install -m644 ${./main.py} tufty2350/modules/common/main.py
      cmp tufty2350/modules/zeniba/zeniba_storage.py ${../storage/zeniba_storage.py}
      ${lib.concatMapStringsSep "\n" (
        m: "install -Dm644 ${m} tufty2350/modules/zeniba/${baseNameOf m}"
      ) modules}
    '';

    installPhase = ''
      runHook preInstall
      b=build-tufty
      python3 -I ${../storage/layout.py} --layout ${layoutHeader} \
        --elf $b/firmware.elf --uf2 $b/firmware.uf2 | tee layout.txt
      install -Dm444 $b/firmware.elf $out/zenibaos-s03-volumes.elf
      install -Dm444 $b/firmware.elf.map $out/zenibaos-s03-volumes.elf.map
      install -Dm444 $b/firmware.dis $out/zenibaos-s03-volumes.dis
      install -Dm444 $b/firmware.uf2 $out/zenibaos-s03-volumes.uf2
      install -Dm444 layout.txt $out/share/zenibaos/layout.txt
      install -Dm444 ${old.passthru.runtimeLib}/lib/libzenibaos.a $out/share/zenibaos/libzenibaos-${old.passthru.rustTarget}.a
      # The S02 image's notices. S03 adds no third-party code.
      mkdir -p $out/share/licenses
      cp -R --no-preserve=mode ${s02}/share/licenses/. $out/share/licenses/
      runHook postInstall
    '';

    meta = old.meta // {
      description = "Tufty 2350 v3.1.1 firmware with the ZenibaOS runtime and services, V1 flash layout, public volume, boot selections and storage recovery (S03)";
    };
  });

  # The S03 boot modules, exactly as frozen, beside the S02 zeniba_storage.
  bootTests = pkgs.stdenv.mkDerivation {
    name = "volumes-boot-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./_boot_fat.py
        ./main.py
        ./zeniba_volumes.py
        ./zeniba_settings.py
        ./zeniba_recovery.py
        ./test
        ../storage/zeniba_storage.py
        ../storage/test/fake/rp2.py
        ../storage/test/gen_layout.py
        ../storage/test/unix-variant
        ../../firmware/storage/zeniba_layout.h
      ];
    };
    PYTHONDONTWRITEBYTECODE = 1;
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      cp -R --no-preserve=mode ${reference.sources.micropython} mp
      cp -R experiment/storage/test/unix-variant mp/ports/unix/variants/zeniba-storage
      # import_shadow.py's builds of the port freeze the modules.
      install -Dm755 ${ports.mpyCross}/bin/mpy-cross mp/mpy-cross/build/mpy-cross
      src=$(mktemp -d "$TMPDIR/src.XXXXXX")
      fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
      cp experiment/volumes/_boot_fat.py experiment/volumes/main.py experiment/volumes/zeniba_*.py \
        experiment/storage/zeniba_storage.py "$src/"
      python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
      cp experiment/storage/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
        experiment/volumes/test/fake/shadowlog.py "$fakes/"
      # _boot_fat.py must keep every extensible built-in of the pinned tree
      # in sys.modules: a same-name file on "/" would win over any it misses.
      for n in $(grep -rhoE '^MP_REGISTER_EXTENSIBLE_MODULE\(MP_QSTR_[a-z0-9_]+' mp/py mp/extmod mp/ports/rp2 \
                   | sed 's/.*MP_QSTR_//' | sort -u); do
        grep -q "\"$n\"" experiment/volumes/_boot_fat.py || { echo "_boot_fat.py misses extensible built-in $n"; exit 1; }
        echo "extensible built-in $n preloaded" >> test-log
      done
      status=0
      python3 -I experiment/volumes/test/run.py --upy ${ports.storage}/bin/micropython \
        --mp mp --src "$src" --fakes "$fakes" --log logs --jobs "$NIX_BUILD_CORES" >> test-log 2>&1 || status=$?
      cat test-log
      [ "$status" -eq 0 ]
      for t in public_mount selection_commit recovery_boot import_shadow; do
        grep -qx "ok   fixture $t" test-log
      done
      test "$(grep -c '^ok   mutant ' test-log)" -eq 21
      grep -qx 's03 host tests: ok' test-log
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp -R test-log logs "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-s03-volumes"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.gcc-arm-embedded
          pkgs.python3
        ];
      }
      ''
        python3 -I ${./audit.py} --image ${image} --s02 ${s02} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --p07-audit ${../network-service/audit.py} \
          --modules ${./_boot_fat.py} ${./main.py} ${lib.concatMapStringsSep " " (m: "${m}") modules} \
          --out "$out"
      '';
in
{
  inherit image bootTests check;
}
