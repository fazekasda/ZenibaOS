# SPDX-License-Identifier: Apache-2.0
# Unit tests of the emulator's flash file builder (tools/sim/mkflash.py), of the
# smoke check's picture handling (tools/sim/smoke.py), of the power-cut check's judgement (tools/sim/powercut.py), of the command that runs
# a badge (tools/sim/badgesim.py) and of the USB serial relay
# (tools/sim/usbserial.py) and its check (tools/sim/usbcheck.py), of the USB/IP server (tools/sim/usbip.py) and of the
# window (tools/sim/window.py, on SDL's dummy display). The output is the test log only; no image is stored.
{ pkgs }:
pkgs.runCommand "check-sim-mkflash"
  {
    nativeBuildInputs = with pkgs; [
      (python3.withPackages (ps: [ ps.pygame-ce ]))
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
    cp ${./powercut.py} tools/sim/powercut.py
    cp ${./test_powercut.py} tools/sim/test_powercut.py
    cp ${./badgesim.py} tools/sim/badgesim.py
    cp ${./test_badgesim.py} tools/sim/test_badgesim.py
    cp ${./usbserial.py} tools/sim/usbserial.py
    cp ${./test_usbserial.py} tools/sim/test_usbserial.py
    cp ${./usbcheck.py} tools/sim/usbcheck.py
    cp ${./test_usbcheck.py} tools/sim/test_usbcheck.py
    cp ${./usbip.py} tools/sim/usbip.py
    cp ${./test_usbip.py} tools/sim/test_usbip.py
    cp ${./window.py} tools/sim/window.py
    cp ${./test_window.py} tools/sim/test_window.py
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
