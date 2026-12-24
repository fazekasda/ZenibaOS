# The CTF's settings schema (docs/ctf-settings.md) on CPython and on the pinned
# MicroPython unix port `port`, then planted defects that the tests must catch
# on both.
{ pkgs, port }:
let
  fs = pkgs.lib.fileset;
in
pkgs.runCommand "ctf-settings-tests"
  {
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./settings_mutants.py
        ./test_settings.py
        ../../apps/ctf/settings.py
        ../../docs/ctf-settings.example.json
        ../../docs/ctf-hotspot.example.json
        ../../docs/ctf-phone.example.json
      ];
    };
    nativeBuildInputs = [ pkgs.python3 ];
    PYTHONDONTWRITEBYTECODE = 1;
    MICROPYTHON = "${port}/bin/micropython";
  }
  ''
    mkdir "$out"
    log=$out/test-log
    cd "$src"
    run() {
      echo "== $*" >> "$log"
      "$@" >> "$log" 2>&1 || { cat "$log"; exit 1; }
    }
    run python3 tests/ctf/test_settings.py
    run "$MICROPYTHON" -X heapsize=96M tests/ctf/test_settings.py
    run python3 tests/ctf/settings_mutants.py python3 "$MICROPYTHON"
    cat "$log"
  ''
