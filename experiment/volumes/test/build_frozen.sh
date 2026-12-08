#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# Builds the pinned unix port with the S03 boot modules and the fakes frozen
# in, as the image freezes the real modules, for import_shadow.py:
#
#   build_frozen.sh <micropython tree> <modules dir> <fakes dir> <build name>
#
# Prints the path of the binary. The tree must have the zeniba-storage
# variant and a built mpy-cross.
set -eu
mp=$1 src=$(cd "$2" && pwd) fakes=$(cd "$3" && pwd) name=$4
work=$(mktemp -d)
# makemanifest.py needs a .py manifest. The manifest uses no micropython-lib
# package; the build only checks that the library directory exists.
mkdir "$work/lib"
touch "$work/lib/README.md"
cat > "$work/manifest.py" <<EOM
freeze("$src")
freeze("$fakes")
EOM
make -C "$mp/ports/unix" -j"${NIX_BUILD_CORES:-4}" VARIANT=zeniba-storage BUILD="build-$name" \
  FROZEN_MANIFEST="$work/manifest.py" MPY_LIB_DIR="$work/lib" > "$mp/build-$name.log" 2>&1 \
  || { cat "$mp/build-$name.log"; exit 1; }
rm -rf "$work"
echo "$(cd "$mp/ports/unix" && pwd)/build-$name/micropython"
