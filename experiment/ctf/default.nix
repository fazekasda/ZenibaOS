# ZenibaOS CTF badge image and the host tests of its two modules (tasks
# CTF05 and CTF06).
#
# image:     the V1 candidate with zeniba_ctfstore and zeniba_mailbox frozen
#            beside the shell and named last in the shell's EXTENSIONS. Those
#            edits and the board name are the whole difference. The
#            candidate's derivation is not touched, so the V1 UF2 stays what
#            it is.
# hostTests: run.py from experiment/launcher/test with ten fixtures and
#            their mutants. On U01's unix port: store.py, cuts.py, mail.py
#            and mailcuts.py (FAT and littlefs on the fake flash) and
#            handover.py and mailshell.py (the whole shell). On the S02
#            port, which has real threads and no GIL: threads.py. On U01's
#            port with nomem-port.patch: nomem.py, memory.py and mailmem.py.
# noBuffer:  that last port, also for the worker's tests (tests/ctf/worker.nix).
# check:     size_budget.py on the audit, then audit.py against the V1
#            candidate and U01 images.
#
# docs/ctf-store.md and docs/ctf-mailbox.md describe the modules and the
# evidence.
{
  pkgs,
  launcher,
  candidate,
  reference,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
  v1 = candidate.image;
  ports = import ../unix-ports.nix { inherit pkgs reference; };
  # The port of nomem.py, memory.py and mailmem.py: like the badge without the
  # static buffer for exceptions raised without memory, and with a switch that
  # makes one allocation fail.
  noBuffer = launcher.port.overrideAttrs (old: {
    name = "zeniba-unix-port-ctf-nomem";
    buildPhase =
      builtins.replaceStrings
        [ "make -C mp/ports/unix" ]
        [ "patch -d mp -p1 --forward < ${./test/nomem-port.patch}\nmake -C mp/ports/unix" ]
        old.buildPhase;
  });
  modules = [
    ./zeniba_ctfstore.py
    ./zeniba_mailbox.py
  ];
  moduleArgs = lib.concatMapStringsSep " " (m: "--module ${m}") modules;
  extensions = ''"zeniba_netapi", "zeniba_power")'';
  withStore = ''"zeniba_netapi", "zeniba_power", "zeniba_ctfstore", "zeniba_mailbox")'';
  # Adds the modules to the shell in file and checks that nothing else moved.
  patchShell = file: ''
    substituteInPlace ${file} --replace-fail '${extensions}' '${withStore}'
    sed 's/${withStore}/${extensions}/' ${file} | cmp - ${../launcher/zeniba_shell.py}
  '';

  image = v1.overrideAttrs (old: {
    pname = "tufty2350-zeniba-ctf-badge";
    MICROPY_GIT_TAG = "bw-1.29.0-gc-zenibaos-ctf-badge";
    MICROPY_GIT_HASH = "bw-1.29.0-gc-zenibaos-ctf-badge";
    objectSeed = v1.objects;
    passthru = old.passthru // {
      candidate = v1;
    };
    postUnpack = old.postUnpack + ''

      # ZenibaOS CTF05 and CTF06: rename the image, freeze the store and the
      # mailbox and attach them.
      sed -i 's|"Pimoroni Tufty 2350 (ZenibaOS V1 candidate)"|"Pimoroni Tufty 2350 (ZenibaOS CTF badge)"|' $board/mpconfigboard.h
      grep -q 'ZenibaOS CTF badge' $board/mpconfigboard.h
      ${lib.concatMapStrings (m: ''
        test ! -e tufty2350/modules/zeniba/${baseNameOf m}
        install -m644 ${m} tufty2350/modules/zeniba/${baseNameOf m}
      '') modules}
      ${patchShell "tufty2350/modules/zeniba/zeniba_shell.py"}
    '';
    installPhase =
      builtins.replaceStrings [ "zenibaos-v1-candidate" ] [ "zenibaos-ctf-badge" ]
        old.installPhase;
    meta = old.meta // {
      description = "The V1 candidate with the CTF's settings, score and message store";
    };
  });

  hostTests = pkgs.stdenv.mkDerivation {
    name = "ctf-store-tests";
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./zeniba_ctfstore.py
        ./zeniba_mailbox.py
        ./test
        ../setup/zeniba_wifi_page.py
        ../setup/zeniba_keyboard.py
        ../setup/zeniba_prefs.py
        ../setup/zeniba_files.py
        ../setup/zeniba_display.py
        ../setup/zeniba_device.py
        ../setup/zeniba_power_page.py
        ../setup/zeniba_time_page.py
        ../setup/zeniba_profile.py
        ../setup/zeniba_system.py
        ../procman/zeniba_procman.py
        ../refapps/zeniba_netapi.py
        ../refapps/zeniba_power.py
        ../refapps/test/fake
        ../launcher/main.py
        ../launcher/zeniba_shell.py
        ../launcher/zeniba_ui.py
        ../launcher/test/run.py
        ../launcher/test/report_size.py
        ../launcher/test/shellkit.py
        ../launcher/test/fake
        ../packages/zeniba_packages.py
        ../netconfig/zeniba_wifi.py
        ../network-service/zeniba_net.py
        ../network-service/zeniba_wifiscan.py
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
      src=$(mktemp -d "$TMPDIR/src.XXXXXX")
      fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
      # What the image freezes: the candidate's modules, the CTF's two and
      # the shell with their names.
      cp experiment/volumes/*.py experiment/storage/zeniba_storage.py experiment/usbdisk/zeniba_disk.py \
        experiment/packages/zeniba_packages.py experiment/netconfig/zeniba_wifi.py experiment/network-service/*.py \
        experiment/launcher/*.py experiment/setup/*.py experiment/procman/zeniba_procman.py \
        experiment/refapps/*.py experiment/ctf/zeniba_*.py "$src/"
      ${patchShell "$src/zeniba_shell.py"}
      python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
      cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
      cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
        experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
      # U04's network stand-ins overlay the launcher's.
      for f in experiment/refapps/test/fake/*.py; do
        cp "$f" "$fakes/"
      done
      : > test-log
      for run in {store,cuts,handover,mail,mailcuts,mailshell}:${launcher.port} threads:${ports.storage} \
        {nomem,memory,mailmem}:${noBuffer}; do
        fixture=''${run%%:*}
        status=0
        python3 -I experiment/launcher/test/run.py --upy "''${run#*:}/bin/micropython" \
          --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
          --fixture "experiment/ctf/test/$fixture.py" --mutants "experiment/ctf/test/''${fixture}_mutants.py" \
          --log "logs/$fixture" --jobs "$NIX_BUILD_CORES" > "$fixture-log" 2>&1 || status=$?
        cat "$fixture-log"
        cat "$fixture-log" >> test-log
        [ "$status" -eq 0 ]
        grep -qx "ok   fixture $fixture" "$fixture-log"
        grep -qx "$fixture: ok" "$fixture-log"
        grep -Eqx 'mutants: ([1-9][0-9]*) passed of \1' "$fixture-log"
        grep -qx "$fixture host tests: ok" "$fixture-log"
      done
      # CI stores this output as one report of at most 2 MiB (ci/results.sh).
      python3 -I experiment/launcher/test/report_size.py $((1024 * 1024)) test-log logs/* > report-size \
        || { cat report-size; exit 1; }
      cat report-size
      cat report-size >> test-log
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp -R test-log logs "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-ctf-badge"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.gcc-arm-embedded
          pkgs.python3
        ];
      }
      ''
        python3 -I ${./test/size_budget.py} ${./audit.py} ${../candidate/audit.py}
        python3 -I ${./audit.py} --image ${image} --v1 ${v1} --u01 ${launcher.image} \
          --layout ${../storage/layout.py} --layout-header ${../../firmware/storage/zeniba_layout.h} \
          --p07-audit ${../network-service/audit.py} --s05-audit ${../usbdisk/audit.py} \
          --candidate-audit ${../candidate/audit.py} --qualification ${../../docs/v1-qualification.md} \
          ${moduleArgs} --shell ${../launcher/zeniba_shell.py} --out "$out"
      '';
in
{
  inherit
    image
    hostTests
    check
    noBuffer
    ;
}
