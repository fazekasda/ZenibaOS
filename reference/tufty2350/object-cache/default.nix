# Reuses compiled objects between the Tufty firmware images.
#
# Every image is the reference build's recipe plus a few edits, so most of its
# objects are byte for byte those of the image it extends. Each image has a
# second output, `objects`: the ccache results its build used. The next image
# names it as `objectSeed`, copies it into its own ccache directory and
# compiles only what changed. The cache is an ordinary store path, so it needs
# no sandbox exception and no state on the host.
#
#   * ccache first compares the source and every header it read (direct mode),
#     then the preprocessed source. docs/reference-build.md describes what the
#     two leave out.
#   * Direct mode would put the day of the build into the key of every file
#     that mentions __DATE__, and `objects` would differ the next day. The
#     compiler takes __DATE__ and __TIME__ from SOURCE_DATE_EPOCH, so ccache
#     ignores the macros and that value is part of the compiler's identity.
#   * collect.py removes the creation times, so `nix build --rebuild` accepts
#     the output.
#   * Every file in the store has the same modification time, which ccache
#     would take for the compiler's identity. The toolchain's store path is
#     the identity instead.
#   * CMake puts -Wno-error=uninitialized in a different place once an image
#     links another SDK library, and ccache hashes arguments in order. The
#     flag cannot change an object, so it is left out of the key. It can change
#     whether a build fails: an image that drops the drivers which add it (bme68x,
#     bme69x) could reuse objects that now fail -Werror=uninitialized. Its
#     `.uncached` build would show the error.
{ pkgs, toolchain }:
let
  collectPython = pkgs.python3.withPackages (ps: [ ps.xxhash ]);
in
# Sourced by the image's configurePhase.
pkgs.writeText "object-cache.sh" ''
  objectCacheSetup() {
    export CCACHE_CONFIGPATH=/dev/null
    export CCACHE_DIR="$NIX_BUILD_TOP/ccache"
    export CCACHE_SLOPPINESS=time_macros
    export CCACHE_COMPILERCHECK="string:${toolchain} $SOURCE_DATE_EPOCH"
    export CCACHE_IGNOREOPTIONS=-Wno-error=uninitialized
    # Off until configurePhase is done: CMake's probes print the names of their
    # random directories, which would end up in `objects`.
    export CCACHE_DISABLE=1
    export CMAKE_C_COMPILER_LAUNCHER=${pkgs.ccache}/bin/ccache
    export CMAKE_CXX_COMPILER_LAUNCHER=${pkgs.ccache}/bin/ccache
    mkdir "$CCACHE_DIR"
    if [ -n "''${objectSeed:-}" ]; then
      # Keep the store's timestamp: collect.py tells old results by it.
      cp -R --no-preserve=mode --preserve=timestamps "$objectSeed/." "$CCACHE_DIR"
    fi
  }

  objectCacheCollect() {
    ${pkgs.ccache}/bin/ccache --show-stats -v
    echo "CPU time, user and system, of the build shell and of its children:"
    times
    ${collectPython}/bin/python3 -I ${./collect.py} "$CCACHE_DIR" "$objects" "$SOURCE_DATE_EPOCH"
  }
''
