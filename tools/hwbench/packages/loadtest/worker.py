# SPDX-License-Identifier: Apache-2.0
#
# The worker of the bench app "loadtest". Loading it takes about eight seconds:
# it imports eight modules and reads their files again and again between them.
# In that time the launcher reads the same drive when HOME opens it. A wrong byte
# or an error of the drive ends the load with a traceback, on purpose.
import time

import _zeniba as z
import zeniba_ipc as ipc

PARTS = 8
ROWS = 200
PART_MS = 1000


def text(n):
    """The file partN.py."""
    return "ROWS = (" + ", ".join([str(x) for x in range(n * 1000, n * 1000 + ROWS)]) + ")\n"


def load():
    reads = 0
    for n in range(PARTS):
        if __import__("part%d" % n).ROWS != tuple(range(n * 1000, n * 1000 + ROWS)):
            raise ValueError("part%d has wrong rows" % n)
        t = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), t) < PART_MS:
            k = reads % PARTS
            if z.read("part%d.py" % k) != text(k).encode():
                raise ValueError("part%d.py reads wrong" % k)
            reads += 1
    return reads


READS = load()


def on_request(ctx, rid, value):
    ipc.reply(rid, READS)


def start(ctx):
    ipc.register("loadtest", on_request)
    print("LOADTEST worker loaded, reads %d" % READS)
