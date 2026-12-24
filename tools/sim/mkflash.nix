# SPDX-License-Identifier: Apache-2.0
# Unit tests of the emulator's flash file builder (tools/sim/mkflash.py) and of
# the smoke check's picture handling (tools/sim/smoke.py). The output is the test
# log only; no image is stored.
{ pkgs }:
pkgs.runCommand "check-sim-mkflash"
  {
    nativeBuildInputs = with pkgs; [
      python3
      dosfstools
      mtools
    ];
    PYTHONDONTWRITEBYTECODE = 1;
  }
  ''
    mkdir -p tools/sim experiment/storage firmware/storage apps
    cp ${./mkflash.py} tools/sim/mkflash.py
    cp ${./test_mkflash.py} tools/sim/test_mkflash.py
    cp ${./smoke.py} tools/sim/smoke.py
    cp ${./test_smoke.py} tools/sim/test_smoke.py
    cp ${../../experiment/storage/layout.py} experiment/storage/layout.py
    cp ${../../firmware/storage/zeniba_layout.h} firmware/storage/zeniba_layout.h
    cp -r ${../../apps/clock} apps/clock
    cp -r ${../../apps/minutely} apps/minutely
    status=0
    python3 -m unittest discover -s tools/sim -p 'test_*.py' -v > test-log.txt 2>&1 || status=$?
    cat test-log.txt
    [ "$status" -eq 0 ]
    mkdir "$out"
    cp test-log.txt "$out/"
  ''
