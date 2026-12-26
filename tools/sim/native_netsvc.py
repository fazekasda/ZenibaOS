# SPDX-License-Identifier: Apache-2.0
#
# zeniba_netsvc for the drawn screens of the native image (tools/sim/smoke.nix).
# On the badge this module is C code. Here the V1 Python service stands behind
# its interface, on the fake port of the shell fixtures, as in workflowTests of
# experiment/netnative/default.nix. The drawings have no network, only the
# shell's own notes about it.
LINK_NAMES = ("off", "joining", "up", "lost", "failed")


def start(z):
    import _zeniba_net
    import zeniba_net as zn
    import zeniba_wifi
    from zeniba_net_device import Port

    _zeniba_net.init()
    svc = zn.Service(Port(), z)
    zeniba_wifi.attach(svc, None)
    return svc


def attach_volume(fs):
    pass


def detach_volume():
    pass
