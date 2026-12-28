# Sandboxed rebuild of the stock Pimoroni Tufty 2350 v3.1.1 MicroPython firmware.
#
# This follows tufty2350/ci/micropython.sh at tag v3.1.1 step by step. Every
# source comes from sources.nix, so CMake never clones or downloads anything.
# Where this derivation departs from the vendor CI, docs/reference-build.md
# records why:
#   * picotool 2.3.0 is built here from pinned source instead of by CMake's
#     FetchContent at configure time,
#   * ccache keeps its results in the Nix store, see object-cache/,
#   * mpy-cross, ffsmake and pioasm are built once, see host-tools.nix,
#   * MicroPython's manifest tool walks frozen-module directories in sorted
#     order, so the firmware does not depend on the build filesystem,
#   * the version string and build date are fixed to the values in the
#     published v3.1.1 image instead of coming from the CI job environment.
{ pkgs }:
let
  inherit (pkgs) lib;
  sources = import ./sources.nix { inherit (pkgs) fetchFromGitHub fetchurl; };

  version = "3.1.1";
  micropythonVersion = "bw-1.29.0-gc";

  # The vendor workflow installs arm-none-eabi-gcc 13.3.Rel1.
  armToolchain = pkgs.gcc-arm-embedded-13;

  littlefs-python = pkgs.python3Packages.buildPythonPackage {
    pname = "littlefs-python";
    version = "0.12.0";
    pyproject = true;
    src = sources.littlefs-python;
    build-system = with pkgs.python3Packages; [
      setuptools
      setuptools-scm
      wheel
      cython
    ];
    pythonImportsCheck = [ "littlefs" ];
  };

  # ci_python_prepare: mpremote's requirements plus ci/requirements.txt.
  # mpy_cross is deliberately absent, as in the vendor CI, so ROMFS keeps .py
  # sources instead of precompiled .mpy files.
  python = pkgs.python3.withPackages (ps: [
    ps.pyserial
    ps.platformdirs
    littlefs-python
  ]);

  # The rp2 port asks Findpicotool.cmake for picotool matching SDK 2.3.0. The
  # vendor configure fetches tag 2.3.0 and builds it with these exact options.
  picotool = pkgs.stdenv.mkDerivation {
    pname = "picotool";
    version = "2.3.0";
    src = sources.picotool;
    nativeBuildInputs = [
      pkgs.cmake
      pkgs.ninja
      armToolchain
      python
    ];
    cmakeFlags = [
      # The vendor builds picotool against MicroPython's patched SDK checkout.
      "-DPICO_SDK_PATH=${buildRoot}/micropython/lib/pico-sdk"
      "-DPICOTOOL_NO_LIBUSB=1"
      "-DPICOTOOL_FLAT_INSTALL=1"
    ];
  };

  # Lay out the sources the way ci_prepare_all leaves CI_BUILD_ROOT, then
  # apply the two vendor patches exactly as ci_micropython_clone does.
  buildRoot = pkgs.runCommand "tufty2350-${version}-source" { nativeBuildInputs = [ pkgs.patch ]; } ''
    place() { mkdir -p "$(dirname "$2")"; cp -R --no-preserve=mode "$1" "$2"; }

    place ${sources.tufty2350} $out/tufty2350

    place ${sources.micropython} $out/micropython
    for sub in pico-sdk cyw43-driver lwip mbedtls micropython-lib tinyusb btstack; do
      rmdir "$out/micropython/lib/$sub"
    done
    place ${sources.pico-sdk} $out/micropython/lib/pico-sdk
    place ${sources.cyw43-driver} $out/micropython/lib/cyw43-driver
    place ${sources.lwip} $out/micropython/lib/lwip
    place ${sources.mbedtls} $out/micropython/lib/mbedtls
    place ${sources.micropython-lib} $out/micropython/lib/micropython-lib
    place ${sources.tinyusb} $out/micropython/lib/tinyusb
    place ${sources.btstack} $out/micropython/lib/btstack
    patch -d $out/micropython/lib/pico-sdk -p1 < $out/tufty2350/ci/pico-sdk-crt0-startup-rosc.patch
    patch -d $out/micropython/lib/cyw43-driver -p1 < $out/tufty2350/ci/cyw43-driver-bounded-auth-retry.patch
    # Not a vendor patch: make the frozen-module order independent of the
    # build filesystem. See docs/reference-build.md.
    patch -d $out/micropython -p1 < ${./micropython-manifest-sorted-walk.patch}

    place ${sources.pimoroni-pico} $out/pimoroni-pico
    pp=$out/pimoroni-pico
    rmdir $pp/drivers/bme280/src $pp/drivers/bme68x/src $pp/drivers/bme69x/src \
      $pp/drivers/bmp280/src $pp/drivers/mlx90640/src $pp/drivers/scd4x/src \
      $pp/drivers/vl53l5cx/src $pp/micropython/modules/qrcode $pp/micropython/modules/ulab
    place ${sources.bme280} $pp/drivers/bme280/src
    place ${sources.bme68x} $pp/drivers/bme68x/src
    place ${sources.bme69x} $pp/drivers/bme69x/src
    place ${sources.bmp280} $pp/drivers/bmp280/src
    place ${sources.mlx90640} $pp/drivers/mlx90640/src
    place ${sources.scd4x} $pp/drivers/scd4x/src
    place ${sources.vl53l5cx} $pp/drivers/vl53l5cx/src
    place ${sources.qrcode} $pp/micropython/modules/qrcode
    place ${sources.ulab} $pp/micropython/modules/ulab

    place ${sources.picovector-micropython} $out/picovector-micropython
    rmdir $out/picovector-micropython/picovector
    place ${sources.picovector} $out/picovector-micropython/picovector

    place ${sources.py_decl} $out/tools/py_decl
    place ${sources.dir2uf2} $out/tools/dir2uf2
    place ${sources.ffsmake} $out/tools/ffsmake
    rmdir $out/tools/ffsmake/oofatfs
    place ${sources.oofatfs} $out/tools/ffsmake/oofatfs
  '';

  objectCache = import ./object-cache {
    inherit pkgs;
    toolchain = armToolchain;
  };
  hostTools = import ./host-tools.nix { inherit pkgs buildRoot; };

  licenseFiles = {
    tufty2350 = "tufty2350/LICENSE";
    micropython = "micropython/LICENSE";
    pico-sdk = "micropython/lib/pico-sdk/LICENSE.TXT";
    pico-sdk-btstack-rp = "micropython/lib/pico-sdk/src/rp2_common/pico_btstack/LICENSE.RP";
    pico-sdk-printf = "micropython/lib/pico-sdk/src/rp2_common/pico_printf/LICENSE";
    cyw43-driver-rp = "micropython/lib/cyw43-driver/LICENSE.RP";
    cyw43-driver = "micropython/lib/cyw43-driver/LICENSE";
    lwip = "micropython/lib/lwip/COPYING";
    mbedtls = "micropython/lib/mbedtls/LICENSE";
    micropython-lib = "micropython/lib/micropython-lib/LICENSE";
    tinyusb = "micropython/lib/tinyusb/LICENSE";
    btstack = "micropython/lib/btstack/LICENSE";
    pimoroni-pico = "pimoroni-pico/LICENSE";
    ulab = "pimoroni-pico/micropython/modules/ulab/LICENSE";
    qrcode = "pimoroni-pico/micropython/modules/qrcode/Readme.markdown";
    bme280 = "pimoroni-pico/drivers/bme280/src/LICENSE";
    bme68x = "pimoroni-pico/drivers/bme68x/src/LICENSE";
    bme69x = "pimoroni-pico/drivers/bme69x/src/LICENSE";
    bmp280 = "pimoroni-pico/drivers/bmp280/src/LICENSE";
    mlx90640 = "pimoroni-pico/drivers/mlx90640/src/LICENSE";
    scd4x = "pimoroni-pico/drivers/scd4x/src/LICENSE";
    pngdec = "picovector-micropython/picovector/lib/pngdec/LICENSE";
    qrcodegen = "picovector-micropython/picovector/lib/qrcodegen/LICENSE";
  };
in
pkgs.stdenv.mkDerivation (finalAttrs: {
  pname = "tufty2350-reference";
  inherit version;
  src = buildRoot;

  # `objects` holds the ccache results of this build. An image that overrides
  # this derivation sets `objectSeed` to the `objects` of the image it extends
  # and compiles only what differs.
  outputs = [ "out" ] ++ lib.optional finalAttrs.shareBuilds "objects";
  objectSeed = null;
  # False gives `passthru.uncached`: every object and host tool compiled in
  # this derivation.
  shareBuilds = true;
  # The cache must not become part of an image's closure.
  disallowedReferences = lib.optionals finalAttrs.shareBuilds (
    [ "objects" ] ++ lib.optional (finalAttrs.objectSeed != null) finalAttrs.objectSeed
  );

  nativeBuildInputs = [
    pkgs.cmake
    pkgs.ninja
    pkgs.gnumake
    armToolchain
    python
    picotool
  ];

  dontStrip = true;
  dontPatchELF = true;
  dontFixup = true;

  # makeversionhdr.py reads these instead of running git describe. The v3.1.1
  # release job ran micropython_version with no board and no TAG_OR_SHA, so the
  # published image reports "bw-1.29.0-gc,  ". Reproduce that string exactly.
  MICROPY_GIT_TAG = "${micropythonVersion},  ";
  MICROPY_GIT_HASH = "${micropythonVersion}-";
  # Commit time of tag v3.1.1, used for __DATE__ and the picotool build date.
  SOURCE_DATE_EPOCH = 1790161465;

  passthru = {
    inherit
      sources
      picotool
      python
      buildRoot
      ;
    # The notices of every third-party source, as this image installs them. An
    # image can take them from here without the image it extends.
    licenses = pkgs.runCommand "tufty2350-licenses" { } ''
      cd ${buildRoot}
      ${lib.concatStrings (
        lib.mapAttrsToList (name: path: ''
          install -Dm444 ${path} $out/${name}/${baseNameOf path}
        '') licenseFiles
      )}
    '';
    uncached = finalAttrs.finalPackage.overrideAttrs {
      shareBuilds = false;
      objectSeed = null;
    };
  };

  unpackPhase = ''
    runHook preUnpack
    cp -R --no-preserve=mode ${buildRoot} root
    export CI_BUILD_ROOT=$PWD/root
    cd "$CI_BUILD_ROOT"
    runHook postUnpack
  '';

  configurePhase = ''
    runHook preConfigure

    pioasmFlags=()
    if [ -n "$shareBuilds" ]; then
      source ${hostTools}
      hostToolsSetup
      source ${objectCache}
      objectCacheSetup
    fi

    # ci_tools_clone: build the ffsmake host tool in place.
    if [ ! -e tools/ffsmake/build/ffsmake ]; then
      cmake -S tools/ffsmake -B tools/ffsmake/build -G Ninja
      cmake --build tools/ffsmake/build
    fi

    # ci_micropython_build_mpy_cross
    if [ -z "''${MICROPY_MPYCROSS:-}" ]; then
      make -C micropython/mpy-cross -j"$NIX_BUILD_CORES"
    fi

    # ci_cmake_configure, with picotool supplied. ccache comes from the
    # environment that objectCacheSetup exports.
    cmake -S micropython/ports/rp2 -B build-tufty -G Ninja \
      -DFETCHCONTENT_FULLY_DISCONNECTED=ON \
      -Dpicotool_DIR=${picotool}/picotool \
      -DPICO_BUILD_DOCS=0 \
      -DPICO_NO_COPRO_DIS=1 \
      -DPIMORONI_PICO_PATH="$CI_BUILD_ROOT/pimoroni-pico" \
      -DPICOVECTOR_MICROPYTHON_DIR="$CI_BUILD_ROOT/picovector-micropython" \
      -DPIMORONI_TOOLS_DIR="$CI_BUILD_ROOT/tools" \
      -DUSER_C_MODULES="$CI_BUILD_ROOT/tufty2350/board/usermodules.cmake" \
      -DMICROPY_BOARD_DIR="$CI_BUILD_ROOT/tufty2350/board" \
      -DMICROPY_BOARD=tufty \
      -DPython_EXECUTABLE=${python}/bin/python3 \
      "''${pioasmFlags[@]}"
    unset CCACHE_DISABLE

    runHook postConfigure
  '';

  buildPhase = ''
    runHook preBuild
    cmake --build build-tufty -j"$NIX_BUILD_CORES"
    runHook postBuild
  '';

  # An override that replaces installPhase still runs this hook.
  postInstall = ''
    if [ -n "$shareBuilds" ]; then
      objectCacheCollect
    fi
  '';

  installPhase = ''
    runHook preInstall
    b=build-tufty
    install -Dm444 $b/firmware.elf $out/tufty2350-reference.elf
    install -Dm444 $b/firmware.elf.map $out/tufty2350-reference.elf.map
    install -Dm444 $b/firmware.dis $out/tufty2350-reference.dis
    install -Dm444 $b/firmware.uf2 $out/tufty2350-reference-code.uf2
    # firmware-romfs.uf2 is what the vendor publishes as tufty-<tag>-micropython.uf2.
    install -Dm444 $b/firmware-romfs.uf2 $out/tufty2350-reference.uf2
    install -Dm444 $b/firmware-romfs-with-filesystem.uf2 $out/tufty2350-reference-with-filesystem.uf2
    install -Dm444 $b/firmware-romfs.bin $out/share/tufty2350-reference/romfs.bin
    install -Dm444 $b/firmware-fatfs.bin $out/share/tufty2350-reference/fatfs.bin
    ${lib.concatStrings (
      lib.mapAttrsToList (name: path: ''
        install -Dm444 ${path} $out/share/licenses/${name}/${baseNameOf path}
      '') licenseFiles
    )}
    runHook postInstall
  '';

  meta = {
    description = "Stock Pimoroni Tufty 2350 MicroPython firmware v${version}, rebuilt from pinned sources";
    platforms = lib.platforms.linux;
  };
})
