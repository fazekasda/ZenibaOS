# ZenibaOS U01 launcher, boot and recovery (task U01).
#
# image:     the integrated V1 candidate so far: the S05 image (S03 volumes
#            and exclusive USB disk mode) with
#              * S04's zeniba_packages and S06's zeniba_wifi frozen beside
#                the S03 modules, and S06's vfs_fat_file.c close patch;
#              * GH01's zeniba_icons beside zeniba_ui: the launcher's frozen icons
#                and the loader of package icons;
#              * zeniba_shell (boot order, launcher, on-screen recovery and
#                the USB disk screen) and a main.py that runs it instead of
#                the P08 gate.
#            The runtime's U01 rule (registration after run() while no
#            launch is pending) is in firmware/runtime and so in every
#            image. The build fails if the ELF or any UF2 block leaves its
#            partition.
# hostTests: fake_names.py (each stand-in has exactly the public names of
#            its C module's table), then run.py with three fixtures and their mutants on the pinned unix
#            port with the S03 storage drivers, the S06 patch, the P05
#            loader, the S05 _zeniba_disk with simulated hooks and the Rust
#            supervisor (host build) behind the zeniba_sv_* functions:
#            shell.py (U01) with mutants.py, seams.py (the extension API for
#            U02-U04) with seams_mutants.py, settings_shell.py (SET00: input
#            repeat, idle, auto blank and the backlight) with
#            settings_shell_mutants.py. Later tasks add their own
#            fixture and mutants module the same way.
# iconTests: tools/launcher_icons/test_icon.py (converter, generated art),
#            then run.py with icons.py and icons_mutants.py (GH01).
# check:     artifact audit of the image against S05.
#
# docs/launcher.md describes the boot, the screens, the interfaces and the
# tests.
{
  pkgs,
  rust,
  usbdisk,
  reference,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
  ports = import ../unix-ports.nix { inherit pkgs rust reference; };
  s05 = usbdisk.image;
  layoutHeader = ../../firmware/storage/zeniba_layout.h;
  closePatch = ../netconfig/c/vfs-fat-close-invalidates.patch;
  # Every Python source the image freezes on top of S05, and the earlier
  # modules the shell calls; the audit finds each one's strings in the ELF.
  modules = [
    ./main.py
    ./zeniba_shell.py
    ./zeniba_ui.py
    ./zeniba_icons.py
    ../packages/zeniba_packages.py
    ../netconfig/zeniba_wifi.py
    ../usbdisk/zeniba_disk.py
    ../volumes/zeniba_volumes.py
    ../volumes/zeniba_settings.py
    ../volumes/zeniba_recovery.py
    ../volumes/_boot_fat.py
  ];

  image = s05.overrideAttrs (old: {
    pname = "tufty2350-zeniba-u01-launcher";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-u01";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-u01";
    # No seed: this image and those built on it must not need the older ones,
    # which take much longer than compiling everything (task E22).
    objectSeed = null;

    passthru = old.passthru // {
      s05 = s05;
    };

    # Runs after the P04, P07, P08, S02, S03 and S05 edits.
    postUnpack = old.postUnpack + ''

      # ZenibaOS U01: rename the image.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS S05 USB disk)"|"Pimoroni Tufty 2350 (ZenibaOS U01 launcher)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS U01 launcher' $board/mpconfigboard.h

      # main.py runs the shell. Replace only the file S05 installed.
      cmp tufty2350/modules/common/main.py ${../usbdisk/main.py}
      cmp tufty2350/modules/common/_boot_fat.py ${../volumes/_boot_fat.py}
      cmp tufty2350/modules/zeniba/zeniba_disk.py ${../usbdisk/zeniba_disk.py}
      cmp tufty2350/modules/zeniba/zeniba_volumes.py ${../volumes/zeniba_volumes.py}
      install -m644 ${./main.py} tufty2350/modules/common/main.py

      # S04 discovery and S06 settings, as their images freeze them.
      test -f tufty2350/modules/zeniba/zeniba_net.py
      for m in zeniba_packages zeniba_wifi zeniba_ui zeniba_icons zeniba_shell; do
        test ! -e tufty2350/modules/zeniba/$m.py
      done
      install -m644 ${../packages/zeniba_packages.py} tufty2350/modules/zeniba/zeniba_packages.py
      install -m644 ${../netconfig/zeniba_wifi.py} tufty2350/modules/zeniba/zeniba_wifi.py
      install -m644 ${./zeniba_ui.py} tufty2350/modules/zeniba/zeniba_ui.py
      install -m644 ${./zeniba_icons.py} tufty2350/modules/zeniba/zeniba_icons.py
      install -m644 ${./zeniba_shell.py} tufty2350/modules/zeniba/zeniba_shell.py

      # S06: a FAT file whose f_close() fails is closed anyway, so no
      # finaliser or soft-reset sweep retries it through a FATFS that
      # vfs_fat_umount() left live (docs/network-config.md).
      need $mp/extmod/vfs_fat_file.c '        // if fs==NULL then the file is closed and in that case this method is a no-op'
      patch -d $mp -p1 --forward --no-backup-if-mismatch < ${closePatch}
      need $mp/extmod/vfs_fat_file.c '                // ZenibaOS S06: the file is closed even when f_close() fails.'
      test "$(grep -c 'self->fp.obj.fs = NULL;' $mp/extmod/vfs_fat_file.c)" -eq 1
    '';

    installPhase = ''
      runHook preInstall
      b=build-tufty
      python3 -I ${../storage/layout.py} --layout ${layoutHeader} \
        --elf $b/firmware.elf --uf2 $b/firmware.uf2 | tee layout.txt
      install -Dm444 $b/firmware.elf $out/zenibaos-u01-launcher.elf
      install -Dm444 $b/firmware.elf.map $out/zenibaos-u01-launcher.elf.map
      install -Dm444 $b/firmware.dis $out/zenibaos-u01-launcher.dis
      install -Dm444 $b/firmware.uf2 $out/zenibaos-u01-launcher.uf2
      install -Dm444 layout.txt $out/share/zenibaos/layout.txt
      install -Dm444 ${closePatch} $out/share/zenibaos/vfs-fat-close-invalidates.patch
      install -Dm444 ${old.passthru.runtimeLib}/lib/libzenibaos.a $out/share/zenibaos/libzenibaos-${old.passthru.rustTarget}.a
      # The notices of the S05 image, which U01 adds none to, from their sources.
      # Taking them from the image would make Nix build all the older images first.
      mkdir -p $out/share/licenses
      cp -R --no-preserve=mode ${reference.licenses}/. $out/share/licenses/
      install -Dm444 ${../../LICENSE} $out/share/licenses/zenibaos/LICENSE
      runHook postInstall
    '';

    meta = old.meta // {
      description = "Tufty 2350 v3.1.1 firmware with the ZenibaOS runtime and services, V1 storage, packages, USB disk mode, saved Wi-Fi settings and the firmware launcher and recovery (U01)";
    };
  });

  hostTests = pkgs.stdenv.mkDerivation {
    name = "launcher-host-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./main.py
        ./zeniba_shell.py
        ./zeniba_ui.py
        ./zeniba_icons.py
        (fs.difference ./test (fs.union ./test/unix ./test/unix-variant))
        ../packages/zeniba_packages.py
        ../netconfig/zeniba_wifi.py
        ../network-service/zeniba_net.py
        ../usbdisk/zeniba_disk.py
        ../usbdisk/test/fake/rp2.py
        ../volumes/_boot_fat.py
        ../volumes/zeniba_volumes.py
        ../volumes/zeniba_settings.py
        ../volumes/zeniba_recovery.py
        ../volumes/test/s03_harness.py
        ../volumes/test/fake
        ../storage/zeniba_storage.py
        ../storage/test/fake/rp2.py
        ../storage/test/gen_layout.py
        ../../firmware/storage/zeniba_layout.h
        # fake_names.py reads the real module tables.
        ../../firmware/runtime/zeniba_runtime.c
        ../../firmware/runtime/zeniba_ipc_py.c
        ../lifecycle/c/modzeniba_board.c
        ../network-service/c/modzeniba_net.c
        # fake_power.py reads the percentage table.
        ../board-services/src/power_calc.c
      ];
    };
    PYTHONDONTWRITEBYTECODE = 1;
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      src=$(mktemp -d "$TMPDIR/src.XXXXXX")
      fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
      # What the U01 image freezes.
      cp experiment/volumes/_boot_fat.py experiment/volumes/zeniba_volumes.py experiment/volumes/zeniba_settings.py \
        experiment/volumes/zeniba_recovery.py experiment/storage/zeniba_storage.py experiment/usbdisk/zeniba_disk.py \
        experiment/packages/zeniba_packages.py experiment/netconfig/zeniba_wifi.py \
        experiment/network-service/zeniba_net.py experiment/launcher/zeniba_shell.py experiment/launcher/zeniba_ui.py experiment/launcher/zeniba_icons.py \
        experiment/launcher/main.py "$src/"
      python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
      cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
      cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
        experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
      # Each stand-in publishes exactly the names of the C module's table.
      python3 -I experiment/launcher/test/fake_names.py \
        experiment/launcher/test/fake/_zeniba.py=firmware/runtime/zeniba_runtime.c:zeniba_module_globals_table \
        experiment/launcher/test/fake/zeniba_ipc.py=firmware/runtime/zeniba_ipc_py.c:zeniba_ipc_globals_table \
        experiment/launcher/test/fake/_zeniba_board.py=experiment/lifecycle/c/modzeniba_board.c:zb_module_globals_table \
        experiment/launcher/test/fake/_zeniba_net.py=experiment/network-service/c/modzeniba_net.c:zn_module_globals_table \
        > test-log
      # The power and rear-light stand-ins follow the badge code (SET04).
      python3 -I experiment/launcher/test/fake_power.py experiment/launcher/test/fake/_zeniba_board.py \
        experiment/board-services/src/power_calc.c >> test-log
      cat test-log
      for pair in shell:mutants seams:seams_mutants settings_shell:settings_shell_mutants; do
        fixture=''${pair%%:*}
        status=0
        python3 -I experiment/launcher/test/run.py --upy ${ports.shell}/bin/micropython \
          --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
          --fixture "$fixture" --mutants "''${pair#*:}" --log "logs/$fixture" \
          --jobs "$NIX_BUILD_CORES" > "$fixture-log" 2>&1 || status=$?
        cat "$fixture-log"
        cat "$fixture-log" >> test-log
        [ "$status" -eq 0 ]
        grep -qx "ok   fixture $fixture" "$fixture-log"
        grep -qx "$fixture: ok" "$fixture-log"
        # Every mutant the module defines was caught.
        grep -Eqx 'mutants: ([1-9][0-9]*) passed of \1' "$fixture-log"
        grep -qx "$fixture host tests: ok" "$fixture-log"
      done
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp -R test-log logs "$out/"
    '';
  };

  iconTests = pkgs.stdenv.mkDerivation {
    name = "launcher-icon-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./main.py
        ./zeniba_shell.py
        ./zeniba_ui.py
        ./zeniba_icons.py
        (fs.difference ./test (fs.union ./test/unix ./test/unix-variant))
        ../../tools/launcher_icons
        ../../apps/citizen
        ../../apps/clock
        ../../apps/ctf
        ../../apps/minutely
        ../procman/zeniba_procman.py
        ../setup/zeniba_prefs.py
        ../setup/zeniba_files.py
        ../refapps/zeniba_power.py
        ../packages/zeniba_packages.py
        ../netconfig/zeniba_wifi.py
        ../network-service/zeniba_net.py
        ../usbdisk/zeniba_disk.py
        ../usbdisk/test/fake/rp2.py
        ../volumes/_boot_fat.py
        ../volumes/zeniba_volumes.py
        ../volumes/zeniba_settings.py
        ../volumes/zeniba_recovery.py
        ../volumes/test/s03_harness.py
        ../volumes/test/fake
        ../storage/zeniba_storage.py
        ../storage/test/fake/rp2.py
        ../storage/test/gen_layout.py
        ../../firmware/storage/zeniba_layout.h
      ];
    };
    PYTHONDONTWRITEBYTECODE = 1;
    nativeBuildInputs = [ pkgs.python3 ];
    dontConfigure = true;
    buildPhase = ''
      runHook preBuild
      python3 -I tools/launcher_icons/test_icon.py > test-log 2>&1 || { cat test-log; exit 1; }
      cat test-log
      src=$(mktemp -d "$TMPDIR/src.XXXXXX")
      fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
      cp experiment/volumes/_boot_fat.py experiment/volumes/zeniba_volumes.py experiment/volumes/zeniba_settings.py \
        experiment/volumes/zeniba_recovery.py experiment/storage/zeniba_storage.py experiment/usbdisk/zeniba_disk.py \
        experiment/packages/zeniba_packages.py experiment/netconfig/zeniba_wifi.py \
        experiment/network-service/zeniba_net.py experiment/launcher/zeniba_shell.py experiment/launcher/zeniba_ui.py \
        experiment/launcher/zeniba_icons.py experiment/launcher/main.py "$src/"
      mkdir "$src/apps"
      cp -R --no-preserve=mode apps/citizen apps/clock apps/ctf apps/minutely "$src/apps/"
      python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
      cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
      cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
        experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
      status=0
      python3 -I experiment/launcher/test/run.py --upy ${ports.shell}/bin/micropython \
        --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
        --fixture icons --mutants icons_mutants --log logs --jobs "$NIX_BUILD_CORES" > icons-log 2>&1 || status=$?
      cat icons-log
      cat icons-log >> test-log
      [ "$status" -eq 0 ]
      grep -qx "ok   fixture icons" icons-log
      grep -Eqx 'mutants: ([1-9][0-9]*) passed of \1' icons-log
      grep -qx "icons host tests: ok" icons-log
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp -R test-log logs "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-u01-launcher"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.gcc-arm-embedded
          pkgs.python3
        ];
      }
      ''
        python3 -I ${./audit.py} --image ${image} --s05 ${s05} \
          --layout ${../storage/layout.py} --layout-header ${layoutHeader} \
          --p07-audit ${../network-service/audit.py} --s05-audit ${../usbdisk/audit.py} \
          --modules ${lib.concatMapStringsSep " " (m: "${m}") modules} \
          --out "$out"
      '';
in
{
  inherit image hostTests iconTests check;
  # The fixtures' unix port, for the candidate's.
  port = ports.shell;
}
