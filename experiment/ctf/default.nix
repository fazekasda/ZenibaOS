# The CTF's two frozen modules and their host tests (tasks CTF05, CTF06 and
# CTF19). The image tufty2350-ctf freezes them (experiment/netnative).
#
# modules:    zeniba_ctfstore.py and zeniba_mailbox.py.
# patchShell: names them last in the EXTENSIONS of a shell and checks that
#             nothing else in the file moved. For the image and for the tests
#             that run a shell as the image has it.
# hostTests:  run.py from experiment/launcher/test with ten fixtures and
#             their mutants, under the V1 shell. On U01's unix port: store.py,
#             cuts.py, mail.py and mailcuts.py (FAT and littlefs on the fake
#             flash) and handover.py and mailshell.py (the whole shell). On
#             the S02 port, which has real threads and no GIL: threads.py. On
#             U01's port with nomem-port.patch: nomem.py, memory.py and
#             mailmem.py.
# noBuffer:   that last port, also for the worker's tests (tests/ctf/worker.nix).
#
# docs/ctf-store.md and docs/ctf-mailbox.md describe the modules and the
# evidence.
{
  pkgs,
  launcher,
  reference,
}:
let
  inherit (pkgs) lib;
  fs = lib.fileset;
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
  extensions = ''"zeniba_netapi", "zeniba_power")'';
  withStore = ''"zeniba_netapi", "zeniba_power", "zeniba_ctfstore", "zeniba_mailbox")'';
  patchShell = file: ''
    cp ${file} "$TMPDIR/shell.before"
    substituteInPlace ${file} --replace-fail '${extensions}' '${withStore}'
    sed 's/${withStore}/${extensions}/' ${file} | cmp - "$TMPDIR/shell.before"
  '';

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
        ../launcher/zeniba_icons.py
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
      # The candidate's frozen modules, the CTF's two and the shell with
      # their names.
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

in
{
  inherit
    modules
    patchShell
    hostTests
    noBuffer
    ;
}
