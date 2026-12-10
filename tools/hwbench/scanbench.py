# SPDX-License-Identifier: Apache-2.0
"""Package generator and scan timing for the H6.14 bench step.

The H6.14 step times ``zeniba_packages.scan()`` on the badge with 5, 30 and
64 trivial packages installed. This module builds those packages on the host
(:func:`package_names`, :func:`package_files`, :func:`generate`), renders the
MicroPython code that times one scan at the badge's raw REPL
(:func:`scan_code`), and parses the lines the code prints
(:func:`parse_scan`).

The packages are ordinary ZenibaOS folders: every one holds a trivial
foreground ``main.py``; every fourth also holds an ``app.json`` and a worker
``bg.py`` so the scan inspects manifests as well as plain folders.

Python 3 standard library only. No I/O except in :func:`generate` and
:func:`main`.
"""

import argparse
import hashlib
import json
import os
import re
import sys

__all__ = [
    "PREFIX",
    "SCAN_REPEATS",
    "package_names",
    "package_files",
    "generate",
    "scan_code",
    "parse_scan",
    "main",
]

PREFIX = "bench"
SCAN_REPEATS = 5
MAX_PACKAGES = 64

_MAIN_TEMPLATE = '''# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS hwbench bench package "{name}": a trivial foreground app for the
# H6.14 package-scan timing run.
import _zeniba as z
import _zeniba_board as b


def draw():
    b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
    b.text(2, 2, "{name}", 1, 0xFFFF)
    b.present()


def start(ctx):
    draw()
'''

_BG_TEMPLATE = '''# SPDX-License-Identifier: Apache-2.0
#
# ZenibaOS hwbench bench package "{name}": a worker that ticks once a second,
# so the H6.14 scan also inspects a combined package with app.json.
import _zeniba as z

S = {{"n": 0}}


def tick(ctx, h):
    S["n"] += 1


def start(ctx):
    z.after(1000, tick, 1000)
'''

_LINE = re.compile(
    r"^SCANBENCH i=(\d+) us=(\d+) free0=(\d+) free1=(\d+) held=(-?\d+)"
    r" state=(\S+) packages=(\d+) ok=(\d+)$"
)


def package_names(count):
    """The ``count`` folder names ``"bench00"`` ... ``"bench63"``.

    Raises ValueError when ``count`` is not between 1 and 64.
    """
    if count < 1 or count > MAX_PACKAGES:
        raise ValueError("count must be 1..%d, not %d" % (MAX_PACKAGES, count))
    return ["%s%02d" % (PREFIX, i) for i in range(count)]


def package_files(index):
    """The files of package number ``index`` as ``{relative path: bytes}``.

    Every package has ``main.py``. When ``index % 4 == 3`` the package is a
    combined one and also has ``app.json`` and the worker ``bg.py``.
    """
    if index < 0 or index > MAX_PACKAGES - 1:
        raise ValueError("package index must be 0..%d, not %d"
                         % (MAX_PACKAGES - 1, index))
    name = "%s%02d" % (PREFIX, index)
    files = {
        "main.py": _MAIN_TEMPLATE.format(name=name).encode("utf-8"),
    }
    if index % 4 == 3:
        manifest = {
            "v": 1,
            "name": "Bench %02d" % index,
            "foreground": "main.py",
            "worker": "bg.py",
            "service": "bench.s%02d" % index,
        }
        files["app.json"] = (
            json.dumps(manifest) + "\n"
        ).encode("utf-8")
        files["bg.py"] = _BG_TEMPLATE.format(name=name).encode("utf-8")
    return files


def generate(dst, count, start=0):
    """Write packages ``start`` to ``start + count - 1`` under ``dst``.

    ``dst`` is created when missing. Refuses with FileExistsError before
    writing anything when a target folder already exists. Returns
    ``{"benchNN/relpath": sha256 hex}`` for every file written.
    """
    package_names(count)
    if start < 0 or start > MAX_PACKAGES - 1:
        raise ValueError("start must be 0..%d, not %d"
                         % (MAX_PACKAGES - 1, start))
    if start + count > MAX_PACKAGES:
        raise ValueError("packages %d..%d exceed the last index %d"
                         % (start, start + count - 1, MAX_PACKAGES - 1))
    targets = [(start + i, os.path.join(dst, "%s%02d" % (PREFIX, start + i)))
               for i in range(count)]
    for _, path in targets:
        if os.path.exists(path):
            raise FileExistsError("refusing to overwrite: " + path)
    os.makedirs(dst, exist_ok=True)
    digests = {}
    for index, folder in targets:
        for rel, data in package_files(index).items():
            path = os.path.join(folder, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
            digests["%s/%s" % (os.path.basename(folder), rel)] = \
                hashlib.sha256(data).hexdigest()
    return digests


def scan_code(repeats=SCAN_REPEATS):
    """The MicroPython code that times ``repeats`` package scans.

    Run it at the badge's raw REPL. Each repeat collects, reads free memory,
    times ``zeniba_packages.scan()``, reads memory again, collects once more
    with the catalog still held, and prints one ``SCANBENCH`` line.
    """
    line_fmt = ("SCANBENCH i=%d us=%d free0=%d free1=%d held=%d "
                "state=%s packages=%d ok=%d")
    code = [
        "import gc, time, zeniba_packages as zp",
        "for i in range(%d):" % repeats,
        "    gc.collect()",
        "    free0 = gc.mem_free()",
        "    begin = time.ticks_us()",
        "    cat = zp.scan()",
        "    end = time.ticks_us()",
        "    free1 = gc.mem_free()",
        "    gc.collect()",
        "    held = free0 - gc.mem_free()",
        "    ok = 0",
        "    for p in cat.packages:",
        '        if p.status() == "ok":',
        "            ok += 1",
        "    print(%r %% (i, time.ticks_diff(end, begin), free0, free1,"
        " held, cat.state, len(cat.packages), ok))" % line_fmt,
    ]
    return "\n".join(code) + "\n"


def parse_scan(text):
    """Summarise the ``SCANBENCH`` lines of one scan timing run.

    Returns a dict with the number of runs, the agreed package count, ok
    count and state, the min, median and max scan time in milliseconds
    (1 decimal), the largest garbage between the two free-memory reads and
    the largest memory held by a scan. Raises ValueError when no line is
    found or the runs disagree.
    """
    runs = []
    for line in text.splitlines():
        m = _LINE.match(line.rstrip("\r"))
        if m:
            runs.append({
                "us": int(m.group(2)),
                "free0": int(m.group(3)),
                "free1": int(m.group(4)),
                "held": int(m.group(5)),
                "state": m.group(6),
                "packages": int(m.group(7)),
                "ok": int(m.group(8)),
            })
    if not runs:
        raise ValueError("no SCANBENCH lines in the output")
    for key in ("state", "packages", "ok"):
        values = set(r[key] for r in runs)
        if len(values) > 1:
            raise ValueError("runs disagree on %s: %r" % (key, sorted(values)))
    ms = sorted(round(r["us"] / 1000.0, 1) for r in runs)
    n = len(ms)
    if n % 2:
        median = ms[n // 2]
    else:
        median = round((ms[n // 2 - 1] + ms[n // 2]) / 2.0, 1)
    return {
        "runs": n,
        "packages": runs[0]["packages"],
        "ok": runs[0]["ok"],
        "state": runs[0]["state"],
        "ms_min": ms[0],
        "ms_median": median,
        "ms_max": ms[-1],
        "garbage_max": max(r["free0"] - r["free1"] for r in runs),
        "held_max": max(r["held"] for r in runs),
    }


def main(argv=None):
    """Command line: generate bench packages under --out."""
    ap = argparse.ArgumentParser(
        description="Generate trivial bench packages for the H6.14 scan timing."
    )
    ap.add_argument("--out", required=True, help="directory to write into")
    ap.add_argument("--count", type=int, required=True,
                    help="number of packages (1..64)")
    ap.add_argument("--start", type=int, default=0,
                    help="first package number (0..63)")
    args = ap.parse_args(argv)
    try:
        digests = generate(args.out, args.count, args.start)
    except (ValueError, FileExistsError) as e:
        print("scanbench: %s" % (e,), file=sys.stderr)
        return 1
    print("wrote %d packages, %d files under %s"
          % (args.count, len(digests), args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
