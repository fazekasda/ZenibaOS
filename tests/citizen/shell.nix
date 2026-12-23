# Runs one citizen fixture and its mutants under the V1 shell: the shell
# fixtures' port, modules and stand-ins, as in experiment/refapps/default.nix,
# with the app's modules copied where run.py can mutate them.
#
# port:    the unix port of the shell fixtures
# app:     the files of apps/citizen the fixture installs
# fixture: the name of a test in this directory; its mutants are in
#          <fixture>_mutants.py
{
  pkgs,
  port,
  name,
  fixture,
  app,
}:
let
  fs = pkgs.lib.fileset;
in
pkgs.stdenv.mkDerivation {
  inherit name;
  src = fs.toSource {
    root = ../..;
    fileset = fs.unions (
      app
      ++ [
        (./. + "/${fixture}.py")
        (./. + "/${fixture}_mutants.py")
        ../../experiment/launcher/main.py
        ../../experiment/launcher/zeniba_shell.py
        ../../experiment/launcher/zeniba_ui.py
        ../../experiment/launcher/zeniba_icons.py
        ../../experiment/launcher/test/run.py
        ../../experiment/launcher/test/shellkit.py
        ../../experiment/launcher/test/fake
        ../../experiment/packages/zeniba_packages.py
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
      ]
    );
  };
  PYTHONDONTWRITEBYTECODE = 1;
  nativeBuildInputs = [ pkgs.python3 ];
  dontConfigure = true;
  buildPhase = ''
    runHook preBuild
    src=$(mktemp -d "$TMPDIR/src.XXXXXX")
    fakes=$(mktemp -d "$TMPDIR/fakes.XXXXXX")
    cp experiment/{launcher,volumes,storage,usbdisk,packages,netconfig,network-service}/*.py "$src/"
    mkdir -p "$src/apps"
    cp -R apps/citizen "$src/apps/"
    python3 -I experiment/storage/test/gen_layout.py firmware/storage/zeniba_layout.h "$fakes/_zeniba_flash.py"
    cp experiment/storage/test/fake/rp2.py "$fakes/rp2_s02.py"
    cp experiment/usbdisk/test/fake/rp2.py experiment/volumes/test/fake/zeniba_p08.py \
      experiment/volumes/test/fake/shadowlog.py experiment/launcher/test/fake/*.py "$fakes/"
    python3 -I experiment/launcher/test/run.py --upy ${port}/bin/micropython \
      --src "$src" --fakes "$fakes" --harness experiment/volumes/test \
      --fixture tests/citizen/${fixture}.py --mutants tests/citizen/${fixture}_mutants.py \
      --log logs --jobs "$NIX_BUILD_CORES" 2>&1 | tee test-log
    grep -qx "${fixture} host tests: ok" test-log
    runHook postBuild
  '';
  installPhase = ''
    mkdir "$out"
    cp -R test-log logs "$out/"
  '';
}
