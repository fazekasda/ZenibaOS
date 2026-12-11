"""Copy the ccache results one build used into a reproducible directory.

usage: collect.py CCACHE_DIR OUT TIMESTAMP

ccache sets a result's modification time when it stores or reuses it. The seed
was copied in with the store's timestamp, 1, so every newer result belongs to
this build and the rest is left behind.

Each result's header records when it was created. That field is set to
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
RESULT = 0

# A result is CCACHE_DIR/a/b/REST, its key in hexadecimal split in three.
# Statistics, tags and locks live beside the results.
RESULT_PATH = re.compile(r"[0-9a-f]/[0-9a-f]/[0-9a-f]{38}")


def normalise(data, timestamp):
    body, checksum = data[:-16], data[-16:]
    if xxhash.xxh3_128_digest(body) != checksum:
        raise ValueError("checksum mismatch")
    magic, version, kind, compression, level, self_contained, _ = HEADER.unpack_from(body)
    if (magic, version, kind, self_contained) != (MAGIC, FORMAT, RESULT, 1):
        raise ValueError("not a self-contained ccache result of format 1")
    body = (
        HEADER.pack(magic, version, kind, compression, level, self_contained, timestamp)
        + body[HEADER.size :]
    )
    return body + xxhash.xxh3_128_digest(body)


def main():
    cache, out, timestamp = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), int(sys.argv[3])
    count = size = 0
    out.mkdir(parents=True)
    for path in sorted(cache.glob("?/?/*")):
        if not RESULT_PATH.fullmatch(str(path.relative_to(cache))) or path.stat().st_mtime <= 1:
            continue
        data = normalise(path.read_bytes(), timestamp)
        target = out / path.relative_to(cache)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        count += 1
        size += len(data)
    if count == 0:
        sys.exit("collect.py: the build left no ccache results")
    print(f"object cache: kept {count} results, {size / 1e6:.1f} MB")


main()
