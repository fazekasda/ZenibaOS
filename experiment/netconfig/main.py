# SPDX-License-Identifier: Apache-2.0
#
# Replaces the S03 main.py in the ZenibaOS S06 image. Everything the S03
# main.py does is unchanged; S06 adds one call. When the public volume is
# usable, the boot reader zeniba_wifi.boot_read() reads the saved network
# configuration (/system/wifi.json) once and logs one line without SSIDs or
# keys. It never writes, never raises and never touches the radio, so a
# missing, malformed or unreadable file leaves the badge offline with every
# other tool working. Joining is zeniba_wifi.start()'s job, which U01 calls
# after the foreground app is running; this image does not join on its
# own. The P08 lifecycle gate still reads its bench provisioning from
# /zeniba-net.json.
import zeniba_volumes

if zeniba_volumes.needs_recovery():
    import zeniba_recovery

    zeniba_recovery.show()
else:
    import zeniba_settings
    import zeniba_wifi

    if not zeniba_volumes.layout_ok():
        for _issue in zeniba_volumes.report()["public_issues"]:
            print("ZenibaOS: public volume layout: " + _issue)
    _sel = zeniba_settings.load()
    print("ZenibaOS: boot selection foreground=%r worker=%r (%s%s)" % (
        _sel["foreground"], _sel["worker"], _sel["source"],
        ", " + _sel["reason"] if _sel["reason"] else ""))
    del _sel
    zeniba_wifi.boot_read(print)
    import zeniba_p08

    zeniba_p08.main()
