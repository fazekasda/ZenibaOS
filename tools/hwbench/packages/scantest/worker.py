# SPDX-License-Identifier: Apache-2.0
#
# The worker of the bench app "scantest": scans from start() and tells the
# foreground what came of it.
import _zeniba as z
import zeniba_ipc as ipc

import scan

S = {}


def on_request(ctx, rid, value):
    ipc.reply(rid, S["scan"].lines())


def tick(ctx, h):
    S["scan"].step()


def start(ctx):
    S["scan"] = scan.Scan("worker")
    # First the service, so that the foreground finds the worker and does not
    # scan itself.
    ipc.register("scantest", on_request)
    z.after(scan.EVERY_MS, tick, scan.EVERY_MS)
    S["scan"].begin()
