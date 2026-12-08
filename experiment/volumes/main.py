# SPDX-License-Identifier: Apache-2.0
#
# Replaces the P08 main.py in the ZenibaOS S03 image. If the public volume
# did not mount, the firmware-resident recovery reports why and the badge
# stays at the REPL with zeniba_recovery.menu() available; no app runs.
# Otherwise it reports the saved boot selection and runs the P08 lifecycle
# gate, as the S02 image does, until U01 replaces it with the launcher.
import zeniba_volumes

if zeniba_volumes.needs_recovery():
    import zeniba_recovery

    zeniba_recovery.show()
else:
    import zeniba_settings

    _sel = zeniba_settings.load()
    print("ZenibaOS: boot selection foreground=%r worker=%r (%s%s)" % (
        _sel["foreground"], _sel["worker"], _sel["source"],
        ", " + _sel["reason"] if _sel["reason"] else ""))
    del _sel
    import zeniba_p08

    zeniba_p08.main()
