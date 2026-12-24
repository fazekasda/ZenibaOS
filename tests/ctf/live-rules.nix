# The rules of the CTF's live rounds (docs/ctf-live-rounds.md), on CPython
# with dnspython as a second DNS parser and on the pinned MicroPython unix
# port `port`, then with planted defects.
{ pkgs, port }:
let
  fs = pkgs.lib.fileset;
in
pkgs.runCommand "ctf-live-rules-tests"
  {
    src = fs.toSource {
      root = ../..;
      fileset = fs.unions [
        ./test_live_rules.py
        ./test_live_rules_mutants.py
        ../../apps/ctf/ranges.py
        ../../apps/ctf/relay.py
        ../../apps/ctf/rounds.py
        ../../apps/ctf/zones.py
      ];
    };
    nativeBuildInputs = [ (pkgs.python3.withPackages (p: [ p.dnspython ])) ];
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
    export REQUIRE_DNSPYTHON=1
    run python3 tests/ctf/test_live_rules.py
    run "$MICROPYTHON" -X heapsize=32M tests/ctf/test_live_rules.py
    unset REQUIRE_DNSPYTHON
    run python3 tests/ctf/test_live_rules_mutants.py
    cat "$log"
  ''
