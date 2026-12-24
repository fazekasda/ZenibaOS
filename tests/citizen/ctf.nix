# The CTF view of the citizen app (docs/ctf-citizen.md): test_ctf.py runs the
# whole app under the shell of the CTF image, with the real worker and
# store, on the unix port `port` of the shell fixtures. ctf_frames.py then
# reads the QR codes in its log with two other decoders. Planted defects must
# fail the fixture.
{ pkgs, port }:
let
  fs = pkgs.lib.fileset;
in
pkgs.stdenv.mkDerivation {
  name = "citizen-ctf-tests";
  src = fs.toSource {
    root = ../..;
    fileset = fs.unions [
      ./ctf_frames.py
      ./test_ctf.py
      ./test_ctf_mutants.py
      ../ctf/fake_znet.py
      ../../apps/citizen/app.json
      ../../apps/citizen/cart.py
      ../../apps/citizen/circuit.py
      ../../apps/citizen/cqr.py
      ../../apps/citizen/ctf.py
      ../../apps/citizen/escape.py
      ../../apps/citizen/jersey10.bin
      ../../apps/citizen/main.py
      ../../apps/citizen/runner.py
      ../../apps/citizen/settings.py
      ../../apps/ctf/app.json
      ../../apps/ctf/game.py
      ../../apps/ctf/live.py
      ../../apps/ctf/ranges.py
      ../../apps/ctf/relay.py
      ../../apps/ctf/rounds.py
      ../../apps/ctf/settings.py
      ../../apps/ctf/web.py
      ../../apps/ctf/worker.py
      ../../apps/ctf/zones.py
      ../../apps/ctf/www
      ../../experiment/board-services/src/clockface.c
      ../../experiment/ctf/zeniba_ctfstore.py
      ../../experiment/launcher/main.py
      ../../experiment/launcher/zeniba_shell.py
      ../../experiment/launcher/zeniba_ui.py
      ../../experiment/launcher/zeniba_icons.py
      ../../experiment/launcher/test/run.py
      ../../experiment/launcher/test/report_size.py
      ../../experiment/launcher/test/shellkit.py
      ../../experiment/launcher/test/fake
      ../../experiment/packages/zeniba_packages.py
      ../../experiment/procman/zeniba_procman.py
      ../../experiment/netconfig/zeniba_wifi.py
      ../../experiment/network-service/zeniba_net.py
      ../../experiment/usbdisk/zeniba_disk.py
      ../../experiment/usbdisk/test/fake/rp2.py
      ../../experiment/volumes/_boot_fat.py
      ../../experiment/volumes/zeniba_volumes.py
      ../../experiment/volumes/zeniba_settings.py
      ../../experiment/volumes/zeniba_recovery.py
      ../../experiment/volumes/test/s03_harness.py
      ../../experiment/volumes/test/fake
      ../../experiment/storage/zeniba_storage.py
      ../../experiment/storage/test/fake/rp2.py
      ../../experiment/storage/test/gen_layout.py
      ../../firmware/storage/zeniba_layout.h
      ../../tools/citizen_art.py
    ];
  };
  PYTHONDONTWRITEBYTECODE = 1;
  nativeBuildInputs = [
    (pkgs.python3.withPackages (ps: [
      ps.numpy
      ps.pillow
      ps.pyzbar
      ps.zxing-cpp
    ]))
  ];
  dontConfigure = true;
  buildPhase = ''
    runHook preBuild
    src=$(mktemp -d "$TMPDIR/src.XXXXXX")
    fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
    cp experiment/{launcher,volumes,storage,usbdisk,packages,netconfig,network-service,procman,ctf}/*.py "$src/"
    # As in the image: the store is the last of the shell's extensions.
    substituteInPlace "$src/zeniba_shell.py" \
      --replace-fail '"zeniba_netapi", "zeniba_power")' '"zeniba_netapi", "zeniba_power", "zeniba_ctfstore")'
    mkdir -p "$src/apps"
    cp -R apps/citizen apps/ctf "$src/apps/"
    python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
    cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
    cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
      experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
    python3 -I experiment/launcher/test/run.py --upy ${port}/bin/micropython \
      --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
      --fixture tests/citizen/test_ctf.py --mutants tests/citizen/test_ctf_mutants.py \
      --log logs/test_ctf --jobs "$NIX_BUILD_CORES" > full-log 2>&1 || { grep -v "^frame: \|^code: " full-log; exit 1; }
    # The frames are data for the next step and not for the report.
    grep -v "^frame: \|^code: " full-log | tee test-log
    grep -qx "test_ctf host tests: ok" test-log
    python3 tests/citizen/ctf_frames.py logs/test_ctf/test_ctf.log | tee frames-log
    grep -qx "citizen ctf frames: ok" frames-log
    cat frames-log >> test-log
    sed -i "/^frame: /d; /^code: /d" logs/test_ctf/*
    # CI stores this output as one report of at most 2 MiB (ci/results.sh).
    python3 -I experiment/launcher/test/report_size.py $((1024 * 1024)) test-log logs/* | tee -a test-log
    runHook postBuild
  '';
  installPhase = ''
    mkdir "$out"
    cp -R test-log logs "$out/"
  '';
}
