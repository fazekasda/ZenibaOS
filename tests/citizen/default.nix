# The Model Citizens badge app's host tests (docs/citizen-app.md): the settings
# reader and the screens on CPython, then both on the pinned MicroPython unix
# port of the launcher fixtures, with the real shell, loader and supervisor.
{ pkgs, launcher }:
let
  fs = pkgs.lib.fileset;
in
pkgs.runCommand "citizen-app-tests"
  {
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./settings_cases.py
        ./test_app.py
        ./test_settings.py
        ./test_vm.py
        ./vm_app.py
        ./vm_settings.py
        ../../apps/citizen/app.json
        ../../apps/citizen/main.py
        ../../apps/citizen/settings.py
        ../../docs/40c3-badge.example.json
        ../../experiment/launcher/main.py
        ../../experiment/launcher/zeniba_shell.py
        ../../experiment/launcher/zeniba_ui.py
        ../../experiment/launcher/zeniba_icons.py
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
      ];
    };
    nativeBuildInputs = [ pkgs.python3 ];
    PYTHONDONTWRITEBYTECODE = 1;
    CITIZEN_MICROPYTHON = "${launcher.port}/bin/micropython";
  }
  ''
    mkdir "$out"
    cd "$src/tests/citizen"
    python3 -m unittest -v test_settings test_app test_vm > "$out/test-log" 2>&1 \
      || { cat "$out/test-log"; exit 1; }
    cat "$out/test-log"
  ''
