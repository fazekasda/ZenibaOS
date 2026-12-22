# The CTF's game rules (docs/ctf-game.md) on CPython and on the pinned
# MicroPython unix port `port`, then planted defects that the tests must catch
# on both.
{ pkgs, port }:
let
  fs = pkgs.lib.fileset;
in
pkgs.runCommand "ctf-game-tests"
  {
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./game_mutants.py
        ./test_game.py
        ../../apps/ctf/game.py
        ../../apps/ctf/rounds.py
        ../../apps/ctf/settings.py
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
    run python3 tests/ctf/test_game.py
    run "$MICROPYTHON" -X heapsize=32M tests/ctf/test_game.py
    run python3 tests/ctf/game_mutants.py python3 "$MICROPYTHON"
    cat "$log"
  ''
