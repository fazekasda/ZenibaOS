# SPDX-License-Identifier: Apache-2.0
#
# One badge boot of an S05 host session (session.py), on the pinned unix
# port with the image's boot modules and the badge's zeniba_disk.c:
#
#   micropython fw_step.py <src> <fakes> <volumes test dir> IMAGE STEP [FILE ...]
#
# IMAGE holds flash from the public partition to the end of flash (the fake
# rp2.FLASH); it is loaded before the step and saved after it. Steps:
#
#   provision   erased flash: private formatted by the boot, public formatted
#               by format_public(CONFIRM), a saved selection
#   normal      a normal boot; reports the volumes and the SHA-256 of each
#               FILE (a path under /system)
#   request     a normal boot, then zeniba_disk.request() (the launcher's
#               entry); reports the reset it asked for
#   recover     a normal boot, then the recovery menu's "d"
#   disk        a disk-mode boot and main.py's export
#
# Prints one line "RESULT <json>".
import binascii
import hashlib
import json
import sys

sys.path.insert(0, sys.argv[3])

import s03_harness as harness  # noqa: E402
from s03_harness import MAIN, PRIVATE, boot, down  # noqa: E402
import _zeniba_disk as zdc  # noqa: E402
import rp2  # noqa: E402

harness.MODULES = harness.MODULES + ("zeniba_disk",)
IMAGE, STEP, FILES = sys.argv[4], sys.argv[5], sys.argv[6:]


def hexdigest(data):
    return binascii.hexlify(hashlib.sha256(data).digest()).decode()


def load():
    with open(IMAGE, "rb") as f:
        n = f.readinto(rp2.FLASH)
    assert n == len(rp2.FLASH), "short image"


def save():
    down()
    with open(IMAGE, "wb") as f:
        f.write(rp2.FLASH)


def volumes(b):
    out = {
        "public": b.zv.public_state()[0],
        "public_reason": b.zv.public_state()[1],
        "needs_recovery": b.zv.needs_recovery(),
        "layout_ok": b.zv.layout_ok(),
        "private": b.zs.private_state()[0],
        "private_sha256": hexdigest(rp2.FLASH[PRIVATE[0]:PRIVATE[0] + PRIVATE[1]]),
        "selection": [b.st.load()["foreground"], b.st.load()["worker"], b.st.load()["source"]],
        "state": zdc.state(),
        "writes": b.writes,
    }
    files = {}
    for name in FILES:
        try:
            with open("/system/" + name, "rb") as f:
                files[name] = hexdigest(f.read())
        except OSError as e:
            files[name] = "errno %d" % e.errno
    out["files"] = files
    return out


class Script:
    def __init__(self, *answers):
        self.answers = list(answers)

    def __call__(self, prompt=""):
        if not self.answers:
            raise EOFError
        return self.answers.pop(0)


result = {"step": STEP}
if STEP == "provision":
    rp2.reset()
    zdc._sim(False, True, True)
    b = boot()
    b.zv.format_public(b.zv.CONFIRM, log=lambda *a: None)
    b.st.save("clock", "ticker")
    result.update(volumes(b))
    save()
else:
    load()
    rp2.gate["public_reads"] = 0
    zdc._sim(STEP == "disk", True, True)
    b = boot()
    result.update(volumes(b))
    if STEP == "request":
        try:
            __import__("zeniba_disk").request(log=lambda *a: None)
        except SystemExit:
            pass
        result["disk_requests"] = zdc._sim_log()[3]
        result["public_after"] = b.zv.public_state()[0]
    elif STEP == "recover":
        try:
            b.rc.menu(Script("d"), lambda *a: None)
        except SystemExit:
            pass
        result["disk_requests"] = zdc._sim_log()[3]
    elif STEP == "disk":
        import zeniba_disk

        n = [0]

        def sleep_ms(ms):
            n[0] += 1
            raise KeyboardInterrupt

        zeniba_disk._sleep = sleep_ms
        try:
            exec(MAIN, {"__name__": "__main__"})
        except KeyboardInterrupt:
            pass
        result["state"] = zdc.state()
        result["usb_starts"] = zdc._sim_log()[0]
        result["public_reads"] = rp2.gate["public_reads"]
    save()
print("RESULT " + json.dumps(result))
