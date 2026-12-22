# The phone rounds of the CTF (docs/ctf-rounds.md), on CPython and on the
# pinned MicroPython unix port `port`, then with planted defects.
{ pkgs, port }:
let
  fs = pkgs.lib.fileset;
in
pkgs.runCommand "ctf-rounds-tests"
  {
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test_rounds.py
        ./test_rounds_mutants.py
        ./vectors.json
        ../../apps/ctf/rounds.py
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
    run python3 tests/ctf/test_rounds.py
    run "$MICROPYTHON" -X heapsize=32M tests/ctf/test_rounds.py
    run python3 tests/ctf/test_rounds_mutants.py
    cat "$log"
  ''
