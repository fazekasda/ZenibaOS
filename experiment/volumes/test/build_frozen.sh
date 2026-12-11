#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# Builds the pinned unix port with the S03 boot modules and the fakes frozen
# in, as the image freezes the real modules, for import_shadow.py:
#
#   build_frozen.sh <micropython tree> <modules dir> <fakes dir> <binary>
#
# Writes the port to <binary>. The tree must have the zeniba-storage variant
# and a built mpy-cross. Every call builds in the tree's build-frozen, so
# one after another they recompile only the frozen modules and link; run one
# at a time per tree.
set -eu
mp=$1 src=$(cd "$2" && pwd) fakes=$(cd "$3" && pwd) out=$4
work=$(mktemp -d)
# makemanifest.py needs a .py manifest. The manifest uses no micropython-lib
# package; the build only checks that the library directory exists.
mkdir "$work/lib"
touch "$work/lib/README.md"
cat > "$work/manifest.py" <<EOM
freeze("$src")
freeze("$fakes")
EOM
# makemanifest.py keeps a compiled module that is newer than its source, and
# a mutant's source can be older than the previous call's build. Start every
# call without any frozen output.
rm -rf "$mp/ports/unix/build-frozen/frozen_mpy" "$mp/ports/unix/build-frozen/"frozen_content.*
make -C "$mp/ports/unix" -j"${NIX_BUILD_CORES:-4}" VARIANT=zeniba-storage BUILD=build-frozen \
  FROZEN_MANIFEST="$work/manifest.py" MPY_LIB_DIR="$work/lib" > "$mp/build-frozen.log" 2>&1 \
  || { cat "$mp/build-frozen.log"; exit 1; }
rm -rf "$work"
cp "$mp/ports/unix/build-frozen/micropython" "$out"
