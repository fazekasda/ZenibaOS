# CTF Controls (docs/ctf-controls.md). test_controls.py uses the app by button
# presses under the shell of the CTF image, with the real worker and
# store and with a fake worker, on the unix port `port` of the shell fixtures.
# The hotspot of the real worker runs on a fake `znet`. Planted defects must fail it.
{
  pkgs,
  port,
}:
let
  fs = pkgs.lib.fileset;
in
pkgs.stdenv.mkDerivation {
  name = "ctf-controls-tests";
  src = fs.toSource {
    root = ../..;
    fileset = fs.unions [
      ./fake_znet.py
      ./test_controls.py
      ./test_controls_mutants.py
      ../../apps/citizen/cqr.py
      ../../apps/ctf/app.json
      ../../apps/ctf/cqr.py
      ../../apps/ctf/game.py
      ../../apps/ctf/live.py
      ../../apps/ctf/ranges.py
      ../../apps/ctf/relay.py
      ../../apps/ctf/main.py
      ../../apps/ctf/rounds.py
      ../../apps/ctf/settings.py
      ../../apps/ctf/web.py
      ../../apps/ctf/worker.py
      ../../apps/ctf/zones.py
      ../../apps/ctf/www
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
    ];
  };
  PYTHONDONTWRITEBYTECODE = 1;
  nativeBuildInputs = [ pkgs.python3 ];
  dontConfigure = true;
  buildPhase = ''
    runHook preBuild
    # An app cannot import from another package, so there are two copies of the
    # QR code module. tests/citizen checks the one of Citizen.
    cmp apps/citizen/cqr.py apps/ctf/cqr.py
    src=$(mktemp -d "$TMPDIR/src.XXXXXX")
    fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
    cp experiment/{launcher,volumes,storage,usbdisk,packages,netconfig,network-service,procman,ctf}/*.py "$src/"
    # As in the image: the store is the last of the shell's extensions.
    substituteInPlace "$src/zeniba_shell.py" \
      --replace-fail '"zeniba_netapi", "zeniba_power")' '"zeniba_netapi", "zeniba_power", "zeniba_ctfstore")'
    mkdir -p "$src/apps"
    cp -R apps/ctf "$src/apps/"
    python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
    cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
    cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
      experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
    python3 -I experiment/launcher/test/run.py --upy ${port}/bin/micropython \
      --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
      --fixture tests/ctf/test_controls.py --mutants tests/ctf/test_controls_mutants.py \
      --log logs/test_controls --jobs "$NIX_BUILD_CORES" 2>&1 | tee test-log
    grep -qx "test_controls host tests: ok" test-log
    # CI stores this output as one report of at most 2 MiB (ci/results.sh).
    python3 -I experiment/launcher/test/report_size.py $((1024 * 1024)) test-log logs/* | tee -a test-log
    runHook postBuild
  '';
  installPhase = ''
    mkdir "$out"
    cp -R test-log logs "$out/"
  '';
}
