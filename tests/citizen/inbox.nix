# The envelope and the inbox of the citizen app (docs/ctf-citizen.md):
# test_inbox.py runs the whole app under the shell as tufty2350-ctf has it,
# with the real store and mailbox, on the unix port `port` of the shell
# fixtures. Planted defects must fail it.
{
  pkgs,
  port,
  ctf,
}:
let
  fs = pkgs.lib.fileset;
in
pkgs.stdenv.mkDerivation {
  name = "citizen-inbox-tests";
  src = fs.toSource {
    root = ../..;
    fileset = fs.unions [
      ./test_inbox.py
      ./test_inbox_mutants.py
      ../../apps/citizen/app.json
      ../../apps/citizen/cart.py
      ../../apps/citizen/circuit.py
      ../../apps/citizen/cqr.py
      ../../apps/citizen/ctf.py
      ../../apps/citizen/escape.py
      ../../apps/citizen/inbox.py
      ../../apps/citizen/jersey10.bin
      ../../apps/citizen/main.py
      ../../apps/citizen/runner.py
      ../../apps/citizen/settings.py
      ../../experiment/ctf/zeniba_ctfstore.py
      ../../experiment/ctf/zeniba_mailbox.py
      ../../experiment/setup/zeniba_wifi_page.py
      ../../experiment/setup/zeniba_keyboard.py
      ../../experiment/setup/zeniba_prefs.py
      ../../experiment/setup/zeniba_files.py
      ../../experiment/setup/zeniba_display.py
      ../../experiment/setup/zeniba_device.py
      ../../experiment/setup/zeniba_power_page.py
      ../../experiment/setup/zeniba_time_page.py
      ../../experiment/setup/zeniba_profile.py
      ../../experiment/setup/zeniba_system.py
      ../../experiment/procman/zeniba_procman.py
      ../../experiment/refapps/zeniba_netapi.py
      ../../experiment/refapps/zeniba_power.py
      ../../experiment/refapps/test/fake
      ../../experiment/netnative/patches/n45-shell-native-service.patch
      ../../experiment/netnative/patches/k09-shell-tick.patch
      ../../experiment/netnative/patches/k09-power-message.patch
      ../../experiment/netnative/patches/k16-shell-stuck.patch
      ../../experiment/netnative/patches/launch-pending-shell.patch
      ../../experiment/netnative/patches/format-stops-apps.patch
      ../../experiment/netnative/test/shell/k16_fake.py
      ../../experiment/launcher/main.py
      ../../experiment/launcher/zeniba_shell.py
      ../../experiment/launcher/zeniba_ui.py
      ../../experiment/launcher/zeniba_icons.py
      ../../experiment/launcher/test/run.py
      ../../experiment/launcher/test/report_size.py
      ../../experiment/launcher/test/shellkit.py
      ../../experiment/launcher/test/fake
      ../../experiment/packages/zeniba_packages.py
      ../../experiment/netconfig/zeniba_wifi.py
      ../../experiment/network-service/zeniba_net.py
      ../../experiment/network-service/zeniba_wifiscan.py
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
    src=$(mktemp -d "$TMPDIR/src.XXXXXX")
    fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
    cp experiment/volumes/*.py experiment/storage/zeniba_storage.py experiment/usbdisk/zeniba_disk.py \
      experiment/packages/zeniba_packages.py experiment/netconfig/zeniba_wifi.py experiment/network-service/*.py \
      experiment/launcher/*.py experiment/setup/*.py experiment/procman/zeniba_procman.py \
      experiment/refapps/*.py experiment/ctf/zeniba_*.py "$src/"
    # The shell of the image: N45, K09 and K16, then the extension list.
    patch -s "$src/zeniba_shell.py" < experiment/netnative/patches/n45-shell-native-service.patch
    patch -s --fuzz=0 --no-backup-if-mismatch "$src/zeniba_shell.py" < experiment/netnative/patches/k09-shell-tick.patch
    patch -s --fuzz=0 --no-backup-if-mismatch "$src/zeniba_power.py" < experiment/netnative/patches/k09-power-message.patch
    patch -s --fuzz=0 --no-backup-if-mismatch "$src/zeniba_shell.py" < experiment/netnative/patches/k16-shell-stuck.patch
    patch -s --fuzz=0 --no-backup-if-mismatch "$src/zeniba_shell.py" < experiment/netnative/patches/launch-pending-shell.patch
    patch -s --fuzz=0 --no-backup-if-mismatch "$src/zeniba_shell.py" < experiment/netnative/patches/format-stops-apps.patch
    ${ctf.patchShell "$src/zeniba_shell.py"}
    mkdir -p "$src/apps"
    cp -R apps/citizen "$src/apps/"
    python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
    cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
    cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
      experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
    # U04's network stand-ins overlay the launcher's.
    for f in experiment/refapps/test/fake/*.py; do
      cp "$f" "$fakes/"
    done
    cat experiment/netnative/test/shell/k16_fake.py >> "$fakes/_zeniba.py"
    python3 -I experiment/launcher/test/run.py --upy ${port}/bin/micropython \
      --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
      --fixture tests/citizen/test_inbox.py --mutants tests/citizen/test_inbox_mutants.py \
      --log logs/test_inbox --jobs "$NIX_BUILD_CORES" 2>&1 | tee test-log
    grep -qx "test_inbox host tests: ok" test-log
    # CI stores this output as one report of at most 2 MiB (ci/results.sh).
    python3 -I experiment/launcher/test/report_size.py $((1024 * 1024)) test-log logs/* | tee -a test-log
    runHook postBuild
  '';
  installPhase = ''
    mkdir "$out"
    cp -R test-log logs "$out/"
  '';
}
