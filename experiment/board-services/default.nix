# Board services for the Tufty 2350 lifecycle experiment (task P02).
#
# firmware:  the bench image, built with the reference build's patched Pico SDK
#            2.3.0, vendor board header, TinyUSB and Arm GCC 13.3.
# hostTests: the device-independent sources, compiled natively with
#            sanitizers and run.
# check:     artifact audit of the bench image.
{ pkgs, reference }:
let
  inherit (pkgs) lib;
  root = reference.buildRoot;
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./board_services.cmake
      ./boardtest
      ./include
      ./src
    ];
  };
  hostSources = [
    "src/frame.c"
    "src/buttons.c"
    "src/time.c"
    "src/rtc_io.c"
    "src/stack.c"
    "src/clockface.c"
    "test/host_tests.c"
  ];

  firmware = pkgs.stdenv.mkDerivation {
    pname = "zenibaos-boardtest";
    version = "0.1.0-dev";
    inherit src;
    nativeBuildInputs = [
      pkgs.cmake
      pkgs.ninja
      pkgs.gcc-arm-embedded-13
      pkgs.python3
    ];
    dontStrip = true;
    dontPatchELF = true;
    dontFixup = true;
    configurePhase = ''
      runHook preConfigure
      cmake -S boardtest -B build -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX="$out" \
        -DFETCHCONTENT_FULLY_DISCONNECTED=ON \
        -DPICO_SDK_PATH=${root}/micropython/lib/pico-sdk \
        -DPICO_TINYUSB_PATH=${root}/micropython/lib/tinyusb \
        -Dpicotool_DIR=${reference.picotool}/picotool \
        -DZENIBA_TUFTY2350_DIR=${root}/tufty2350 \
        -DPIMORONI_PICO_PATH=${root}/pimoroni-pico \
        -DZENIBA_BOARDTEST_VERSION=0.1.0-dev
      cd build
      runHook postConfigure
    '';
    postInstall = ''
      install -Dm444 ${root}/micropython/lib/pico-sdk/LICENSE.TXT "$out/share/licenses/pico-sdk/LICENSE.TXT"
      install -Dm444 ${root}/micropython/lib/tinyusb/LICENSE "$out/share/licenses/tinyusb/LICENSE"
      install -Dm444 ${root}/tufty2350/LICENSE "$out/share/licenses/tufty2350/LICENSE"
      install -Dm444 ${root}/pimoroni-pico/LICENSE "$out/share/licenses/pimoroni-pico/LICENSE"
    '';
  };

  hostTests = pkgs.stdenv.mkDerivation {
    name = "board-services-host-tests";
    src = lib.fileset.toSource {
      root = ./.;
      fileset = lib.fileset.unions [
        ./include
        ./src
        ./test
      ];
    };
    dontConfigure = true;
    # -O0 is one of the tested levels, and fortify warns without optimization.
    hardeningDisable = [ "fortify" ];
    buildPhase = ''
      runHook preBuild
      for opt in -O0 -O2; do
        cc -std=c11 -Wall -Wextra -Werror $opt -fsanitize=address,undefined \
          -fno-sanitize-recover=all -Iinclude ${lib.concatStringsSep " " hostSources} \
          -o host_tests
        echo "== $opt" >> test-log
        ./host_tests >> test-log
        # The GPIO adapter src/input.c against mocked SDK registers.
        cc -std=c11 -Wall -Wextra -Werror $opt -fsanitize=address,undefined \
          -fno-sanitize-recover=all -Iinclude -Itest/mock src/buttons.c test/input_tests.c \
          -o input_tests
        ./input_tests >> test-log
        # What src/display.c keeps across a soft reset, against the same mocks.
        cc -std=c11 -Wall -Wextra -Werror -Wno-unused-function $opt -fsanitize=address,undefined \
          -fno-sanitize-recover=all -Iinclude -Itest/mock src/frame.c test/display_tests.c -lm \
          -o display_tests
        ./display_tests >> test-log
        # The power service (src/power.c) against its own mocks, and its
        # arithmetic against the vendor formulas.
        cc -std=c11 -Wall -Wextra -Werror $opt -fsanitize=address,undefined \
          -fno-sanitize-recover=all -Iinclude -Itest/mock_power src/power_calc.c test/power_tests.c -lm \
          -o power_tests
        ./power_tests >> test-log
      done
      runHook postBuild
    '';
    installPhase = ''
      mkdir "$out"
      cp test-log "$out/"
    '';
  };

  check =
    pkgs.runCommand "check-tufty2350-boardtest"
      {
        nativeBuildInputs = [
          pkgs.picotool
          pkgs.gcc-arm-embedded-13
          pkgs.python3
        ];
      }
      ''
        python3 -I ${./check.py} --firmware ${firmware} --out "$out"
      '';
in
{
  inherit firmware hostTests check;
}
