# The citizen app's artwork and game rules (docs/citizen-app.md), each on
# CPython and on the pinned MicroPython unix port `port`.
{ pkgs, port }:
let
  fs = pkgs.lib.fileset;
  # FONT_URL and FONT_SHA256 of tools/citizen_art.py, which refuses any other.
  font = pkgs.fetchurl {
    url = "https://raw.githubusercontent.com/googlefonts/soft-type-jersey/d8446c4c9c2ba14cf408c295be35213c006e19ff/fonts/ttf/Jersey10-Regular.ttf";
    sha256 = "db9cbd091617048a145d249daa2b815fe7083be6ab66ac26626e21a4e01c3e82";
  };
in
pkgs.runCommand "citizen-game-tests"
  {
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test_art.py
        ./test_circuit.py
        ./test_escape.py
        ./test_runner.py
        ../../apps/citizen
        ../../experiment/board-services/src/clockface.c
        ../../tools/citizen_art.py
      ];
    };
    nativeBuildInputs = [ (pkgs.python3.withPackages (ps: [ ps.fonttools ])) ];
    PYTHONDONTWRITEBYTECODE = 1;
    MICROPYTHON = "${port}/bin/micropython";
    JERSEY10_TTF = font;
  }
  ''
    mkdir "$out"
    log=$out/test-log
    cd "$src"
    run() {
      echo "== $*" >> "$log"
      "$@" >> "$log" 2>&1 || { cat "$log"; exit 1; }
    }
    run python3 -m unittest -v tests/citizen/test_art.py
    # The only text that differs between two builds.
    sed -i "s/^\(Ran [0-9]* tests\) in .*/\1/" "$log"
    # The font and the port are both here, so nothing may be skipped.
    if grep skipped "$log"; then exit 1; fi
    for game in escape runner circuit; do
      run python3 tests/citizen/test_$game.py
      run "$MICROPYTHON" -X heapsize=96M tests/citizen/test_$game.py
    done
    cat "$log"
  ''
