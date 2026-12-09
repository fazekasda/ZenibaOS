#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Checks that each Python stand-in publishes exactly the names of the C
module it stands in for.

  fake_names.py <fake.py>=<module.c>:<globals table> ...

The real names are read from the C source: every MP_QSTR_<name> key of the
named mp_rom_map_elem_t table, except __name__. The stand-in's public names
are its module-level bindings (assignments, def, class, import aliases)
that do not start with an underscore, found with ast without importing it.
A guest that runs against a stand-in can then use only names the device
has, and a name added to the C table shows up as missing here. Prints one
line per pair and exits 1 on any difference.
"""
import ast
import re
import sys


def c_names(path, table):
    text = open(path).read()
    m = re.search(r"\b%s\[\]\s*=\s*\{(.*?)\n\};" % re.escape(table), text, re.S)
    if m is None:
        raise SystemExit("FAIL %s: no table %s" % (path, table))
    keys = re.findall(r"\{\s*MP_ROM_QSTR\(MP_QSTR_(\w+)\)", m.group(1))
    return set(k for k in keys if k != "__name__")


def targets(node):
    if isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, (ast.Tuple, ast.List)):
        for e in node.elts:
            yield from targets(e)


def py_names(path):
    tree = ast.parse(open(path).read(), path)
    out = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                out.update(targets(t))
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            out.update(targets(node.target))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                out.add((a.asname or a.name).split(".")[0])
    return set(n for n in out if not n.startswith("_"))


def main(pairs):
    bad = 0
    for pair in pairs:
        fake, real = pair.split("=", 1)
        src, table = real.rsplit(":", 1)
        want, have = c_names(src, table), py_names(fake)
        extra, missing = sorted(have - want), sorted(want - have)
        name = fake.rsplit("/", 1)[-1]
        if len(want) < 3 or extra or missing:
            bad += 1
            print("FAIL fake names %s: not in %s: %r; missing: %r" % (name, table, extra, missing))
        else:
            print("ok   fake names %s: the %d names of %s" % (name, len(want), table))
    return bad


if __name__ == "__main__":
    sys.exit(1 if main(sys.argv[1:]) else 0)
