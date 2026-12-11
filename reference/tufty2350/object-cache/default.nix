# Reuses compiled objects between the Tufty firmware images.
#
# Every image is the reference build's recipe plus a few edits, so most of its
# objects are byte for byte those of the image it extends. Each image has a
# second output, `objects`: the ccache results its build used. The next image
# names it as `objectSeed`, copies it into its own ccache directory and
# compiles only what changed. The cache is an ordinary store path, so it needs
# no sandbox exception and no state on the host.
#
#   * Only ccache's preprocessor mode is used. Its direct mode records file
#     times, which would make `objects` differ between two builds.
#   * cpp-with-text.c tightens that mode, so that an object is reused only
#     when a cold build would give the same bytes, debug columns included.
#   * collect.py removes the creation times, so `nix build --rebuild` accepts
#     the output.
#   * Every file in the store has the same modification time, which ccache
#     would take for the compiler's identity. The toolchain's store path is
#     the identity instead.
#   * CMake puts -Wno-error=uninitialized in a different place once an image
#     links another SDK library, and ccache hashes arguments in order. The
#     flag cannot change an object, so it is left out of the key.
{ pkgs, toolchain }:
let
  cppWithText = pkgs.runCommandCC "cpp-with-text" { buildInputs = [ pkgs.xxhash ]; } ''
    mkdir -p $out/bin
    $CC -O2 -Wall -Wextra -Werror ${./cpp-with-text.c} -o $out/bin/cpp-with-text
  '';
  collectPython = pkgs.python3.withPackages (ps: [ ps.xxhash ]);
in
# Sourced by the image's configurePhase.
pkgs.writeText "object-cache.sh" ''
  objectCacheSetup() {
    export CCACHE_CONFIGPATH=/dev/null
    export CCACHE_DIR="$NIX_BUILD_TOP/ccache"
    export CCACHE_NODIRECT=1
    export CCACHE_COMPILERCHECK="string:${toolchain}"
    export CCACHE_IGNOREOPTIONS=-Wno-error=uninitialized
    export CCACHE_PREFIX_CPP=${cppWithText}/bin/cpp-with-text
    export CMAKE_C_COMPILER_LAUNCHER=${pkgs.ccache}/bin/ccache
    export CMAKE_CXX_COMPILER_LAUNCHER=${pkgs.ccache}/bin/ccache
    mkdir "$CCACHE_DIR"
    if [ -n "''${objectSeed:-}" ]; then
      # Keep the store's timestamp: collect.py tells old results by it.
      cp -R --no-preserve=mode --preserve=timestamps "$objectSeed/." "$CCACHE_DIR"
    fi
  }

  objectCacheCollect() {
    ${pkgs.ccache}/bin/ccache --show-stats
    echo "CPU time, user and system, of the build shell and of its children:"
    times
    ${collectPython}/bin/python3 -I ${./collect.py} "$CCACHE_DIR" "$objects" "$SOURCE_DATE_EPOCH"
  }
''
