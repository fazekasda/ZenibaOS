# mpy-cross, ffsmake and pioasm: the programs the firmware build compiles for
# the build machine. They are built here once from the reference sources, where
# every image would otherwise build the same three again.
#
# The result is a script for an image's configurePhase, to be sourced in the
# image's source tree. It points the firmware build at each tool, but only while the sources the tool is built from equal the reference
# sources. An image that patches them builds its own tool.
{ pkgs, buildRoot }:
let
  inherit (pkgs) lib;

  # What each tool is compiled from, below CI_BUILD_ROOT.
  mpyCrossSources = [
    "micropython/extmod/modplatform.h"
    "micropython/mpy-cross"
    "micropython/py"
    "micropython/shared/runtime"
  ];
  ffsmakeSources = [ "tools/ffsmake" ];
  pioasmSources = [
    "micropython/lib/pico-sdk/pico_sdk_version.cmake"
    "micropython/lib/pico-sdk/tools/pioasm"
  ];

  tools = pkgs.stdenv.mkDerivation {
    name = "tufty2350-host-tools";
    nativeBuildInputs = [
      pkgs.cmake
      pkgs.ninja
      pkgs.python3
    ];
    dontUnpack = true;
    dontFixup = true;
    configurePhase = ''
      runHook preConfigure
      cp -R --no-preserve=mode ${buildRoot} root
      cd root
      export CI_BUILD_ROOT=$PWD
      cmake -S tools/ffsmake -B tools/ffsmake/build -G Ninja
      # The options the SDK's Findpioasm.cmake passes.
      sdk=micropython/lib/pico-sdk
      version=$(sed -nE 's/^ *set\(PICO_SDK_VERSION_(MAJOR|MINOR|REVISION) ([0-9]+)\)$/\2/p' $sdk/pico_sdk_version.cmake | paste -sd.)
      cmake -S $sdk/tools/pioasm -B pioasm-build -G Ninja \
        -DPIOASM_FLAT_INSTALL=1 \
        -DPIOASM_VERSION_STRING="$version" \
        -DCMAKE_INSTALL_PREFIX="$out"
      runHook postConfigure
    '';
    buildPhase = ''
      runHook preBuild
      cmake --build tools/ffsmake/build
      cmake --build pioasm-build
      make -C micropython/mpy-cross -j"$NIX_BUILD_CORES"
      # mpyCrossSources must cover every file mpy-cross was compiled from, or
      # the comparison in hostToolsSetup would miss a change.
      (
        cd micropython/mpy-cross
        find build -name '*.P' -exec cat {} + | tr -s ' \\' '\n\n' | grep '\.[ch]$' | sort -u \
          | xargs realpath | sed -n "s|^$CI_BUILD_ROOT/||p"
      ) | sort -u > mpy-cross-sources
      grep -qx 'micropython/py/compile.c' mpy-cross-sources
      if grep -vE '^(${lib.concatStringsSep "|" mpyCrossSources})(/|$)' mpy-cross-sources; then
        echo "mpy-cross reads sources that host-tools.nix does not compare" >&2
        exit 1
      fi
      runHook postBuild
    '';
    installPhase = ''
      runHook preInstall
      cmake --install pioasm-build
      install -Dm555 tools/ffsmake/build/ffsmake "$out/ffsmake"
      install -Dm555 micropython/mpy-cross/build/mpy-cross "$out/mpy-cross"
      runHook postInstall
    '';
  };
in
pkgs.writeText "tufty2350-host-tools.sh" ''
  # True when none of the given paths differs from the reference sources.
  hostToolSourcesUnchanged() {
    local path
    for path; do
      diff -rq "${buildRoot}/$path" "$path" || return 1
    done
  }

  hostToolsSetup() {
    if hostToolSourcesUnchanged ${toString ffsmakeSources}; then
      install -Dm755 ${tools}/ffsmake tools/ffsmake/build/ffsmake
    fi
    if hostToolSourcesUnchanged ${toString mpyCrossSources}; then
      # With this set, py/mkrules.cmake defines no rule for mpy-cross. ninja
      # would run that rule even if the binary were already in place.
      export MICROPY_MPYCROSS=${tools}/mpy-cross
    fi
    pioasmFlags=()
    if hostToolSourcesUnchanged ${toString pioasmSources}; then
      pioasmFlags=(-Dpioasm_DIR=${tools}/pioasm)
    fi
  }
''
