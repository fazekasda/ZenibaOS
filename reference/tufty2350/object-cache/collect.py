"""Copy the ccache entries one build used into a reproducible directory.

usage: collect.py CCACHE_DIR OUT TIMESTAMP

An entry is a result, which holds an object, or a manifest, which lists the
headers a result was compiled from. ccache sets an entry's modification time
when it stores or reads it. The seed was copied in with the store's timestamp,
1, so every newer entry belongs to this build and the rest is left behind.

Each entry's header records when it was created. That field is set to
TIMESTAMP and the checksum at the end of the file recomputed, so that the
directory depends only on the compiler's output. The layout is ccache's
src/ccache/core/cacheentry.cpp, entry format 1. Anything else fails the build.
"""

import pathlib
import re
import struct
import sys

import xxhash

# magic, format, entry type, compression type, level, self contained, created
HEADER = struct.Struct(">HBBBbBQ")
MAGIC = 0xCCAC
FORMAT = 1
KINDS = {0: "results", 1: "manifests"}

# An entry is CCACHE_DIR/a/b/REST, its key in hexadecimal split in three.
# Statistics, tags and locks live beside the entries.
ENTRY_PATH = re.compile(r"[0-9a-f]/[0-9a-f]/[0-9a-f]{38}")


def normalise(data, timestamp):
    body, checksum = data[:-16], data[-16:]
    if xxhash.xxh3_128_digest(body) != checksum:
        raise ValueError("checksum mismatch")
    magic, version, kind, compression, level, self_contained, _ = HEADER.unpack_from(body)
    if (magic, version, self_contained) != (MAGIC, FORMAT, 1) or kind not in KINDS:
        raise ValueError("not a self-contained ccache entry of format 1")
    body = (
        HEADER.pack(magic, version, kind, compression, level, self_contained, timestamp)
        + body[HEADER.size :]
    )
    return kind, body + xxhash.xxh3_128_digest(body)


def main():
    cache, out, timestamp = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), int(sys.argv[3])
    counts = dict.fromkeys(KINDS, 0)
    size = 0
    out.mkdir(parents=True)
    for path in sorted(cache.glob("?/?/*")):
        if not ENTRY_PATH.fullmatch(str(path.relative_to(cache))) or path.stat().st_mtime <= 1:
            continue
        kind, data = normalise(path.read_bytes(), timestamp)
        target = out / path.relative_to(cache)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        counts[kind] += 1
        size += len(data)
    if not all(counts.values()):
        sys.exit(f"collect.py: the build left no ccache results or no manifests: {counts}")
    kept = ", ".join(f"{count} {KINDS[kind]}" for kind, count in counts.items())
    print(f"object cache: kept {kept}, {size / 1e6:.1f} MB")


main()
