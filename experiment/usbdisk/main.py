# SPDX-License-Identifier: Apache-2.0
#
# Replaces the S03 main.py in the ZenibaOS S05 image. A disk-mode boot
# (double-tap RESET, or zeniba_disk.request() from the launcher or recovery)
# runs USB disk mode and nothing else: no guest, board service or radio is
# started, and the public volume, which _boot_fat.py released instead of
# mounting, is exported to the USB host until the eject resets the badge. If
# the export is refused, the recovery report is shown instead; the volume
# stays released and nothing runs.
#
# Any other boot is S03's: recovery if the public volume is unusable (its
# menu now offers disk mode), otherwise the saved boot selection and the P08
# lifecycle gate until U01 replaces it with the launcher.
import zeniba_disk
import zeniba_volumes

if zeniba_disk.disk_boot():
    if not zeniba_disk.run():
        import zeniba_recovery

        zeniba_recovery.show()
elif zeniba_volumes.needs_recovery():
    import zeniba_recovery

    zeniba_recovery.show()
else:
    import zeniba_settings

    if not zeniba_volumes.layout_ok():
        for _issue in zeniba_volumes.report()["public_issues"]:
            print("ZenibaOS: public volume layout: " + _issue)
    _sel = zeniba_settings.load()
    print("ZenibaOS: boot selection foreground=%r worker=%r (%s%s)" % (
        _sel["foreground"], _sel["worker"], _sel["source"],
        ", " + _sel["reason"] if _sel["reason"] else ""))
    del _sel
    import zeniba_p08

    zeniba_p08.main()
