#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Writes a host _zeniba_flash.py with the constants modzeniba_flash.c
exports, read from zeniba_layout.h:  gen_layout.py <zeniba_layout.h> <out.py>"""
import re
import sys

defs = {}
with open(sys.argv[1]) as f:
    for line in f:
        m = re.match(r"#define (ZF_[A-Z0-9_]+) (0x[0-9A-Fa-f]+|\d+)u?\s*$", line)
        if m:
            defs[m.group(1)] = int(m.group(2), 0)
defs["ZF_STORAGE_OFFSET"] = defs["ZF_PUBLIC_OFFSET"]
defs["ZF_STORAGE_BYTES"] = defs["ZF_PUBLIC_BYTES"] + defs["ZF_PRIVATE_BYTES"]
names = ("PUBLIC_OFFSET", "PUBLIC_BYTES", "PRIVATE_OFFSET", "PRIVATE_BYTES",
         "STORAGE_OFFSET", "STORAGE_BYTES", "SECTOR_BYTES")
with open(sys.argv[2], "w") as f:
    f.write("# Generated from zeniba_layout.h for host tests.\n")
    for n in names:
        f.write("%s = %d\n" % (n, defs["ZF_" + n]))
