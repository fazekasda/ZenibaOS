# SPDX-License-Identifier: Apache-2.0
#
# S03 host fixture: the image's main.py after the boot mount, and the
# firmware-resident recovery. With the public volume unusable, main.py must
# show recovery and run no app; the console menu must cancel on anything but
# the confirmation phrase, retry, and format the public volume while keeping
# private settings. Recovery must work with both volumes unusable and after
# either has been formatted. docs/volumes.md, "Recovery", lists the cases.
import sys

from s03_harness import (
    MAIN, PRIVATE, PUBLIC, SECTOR, TAIL, VENDOR_FILES, boot, case, check, digest, digests, down,
    finish, make_legacy_private, make_vendor_fat, public_files, raw_files,
)
import _zeniba_flash as zf
import rp2
import zeniba_p08


def run_main():
    """Runs the image's main.py after a boot. Returns whether the P08 gate
    (the app path) ran."""
    before = zeniba_p08.ran[0]
    exec(MAIN, {"__name__": "__main__"})
    return zeniba_p08.ran[0] > before


def script(*answers):
    """An input() stand-in that replays answers, then raises EOFError."""
    queue = list(answers)
    prompts = []

    def read(prompt=""):
        prompts.append(prompt)
        if not queue:
            raise EOFError
        return queue.pop(0)

    read.prompts = prompts
    return read


def corrupt_public():
    for i in range(0, 4 * SECTOR, 7):
        rp2.FLASH[PUBLIC[0] + i] = 0xA5


# ---- healthy storage: the app path runs ----
case("healthy storage")
make_vendor_fat()
b = boot()
b.st.save("clock", None)
down()
b = boot()
check(run_main(), "healthy: main.py runs the app path (P08 gate)")
check("zeniba_recovery" not in sys.modules or not b.zv.needs_recovery(), "healthy: no recovery needed")
check(b.st.current()["foreground"] == "clock", "healthy: main.py loaded the saved selection")
down()

# ---- corrupt public: recovery, no app ----
case("a volume whose layout directories are named APPS and Assets")
raw_files("fat", PUBLIC[0], PUBLIC[1], {b"APPS/clock/main.py": b"x\n"}, (b"APPS", b"APPS/clock", b"Assets"))
b = boot()
b.st.save("clock", None)
down()
d0 = digests()
b = boot()
check(run_main() and not b.zv.needs_recovery() and b.zv.layout_ok() and digests() == d0,
      "APPS/Assets: main.py runs the app path, no recovery, nothing written")
down()

case("corrupt public volume")
make_vendor_fat()
b = boot()
b.st.save("clock", "weather")
down()
corrupt_public()
b = boot()
d0 = digests()
check(b.public[0] == b.zv.CORRUPT and not run_main(), "corrupt: main.py shows recovery and runs no app")
check(digests() == d0, "corrupt: main.py and recovery wrote nothing")
lines = b.rc.lines()
check(any("corrupt" in l for l in lines) and any("picotool save" in l for l in lines),
      "corrupt: the report names the state and how to save the partition first (%r)" % (lines,))
# picotool takes the file type from the name and refuses `.img`. A raw copy is
# `.bin`. The range is the public partition, in the badge's address space.
START = 0x10000000 + zf.STORAGE_OFFSET + PUBLIC[0]
command = [l.split("`")[1].split() for l in lines if "`picotool save" in l]
check(len(command) == 1 and command[0][:3] == ["picotool", "save", "-r"]
      and [int(a, 16) for a in command[0][3:5]] == [START, START + PUBLIC[1]]
      and len(command[0]) == 6 and command[0][5].endswith(".bin"),
      "corrupt: the save command names the public partition and a .bin file (%r)" % (command,))

# Anything but the phrase cancels and writes nothing.
log = []
for answers in (("x", "p", "no", "q"), ("p", "erase public", "q"), ("p", " ERASE  PUBLIC", "q"), ("p",)):
    read = script(*answers)
    b.rc.menu(read=read, log=log.append)
    check(digests() == d0 and b.zv.public_state()[0] == b.zv.CORRUPT,
          "menu %r: cancelled, nothing written, still corrupt" % (answers,))
check(any("Cancelled; nothing was written." in l for l in log), "menu: the cancellation is reported")
check(b.rc.format_public(read=script(), log=log.append) == b.rc.CANCELLED and digests() == d0,
      "format_public with no answer (EOF) is cancelled")
# Retry while still corrupt, then format with the phrase.
b.rc.menu(read=script("r", "q"), log=log.append)
check(b.zv.public_state()[0] == b.zv.CORRUPT and digests() == d0, "menu r: retry leaves it corrupt, nothing written")
priv0, tail0 = digest(PRIVATE), digest(TAIL)
b.rc.menu(read=script("p", "ERASE PUBLIC", "q"), log=log.append)
check(b.zv.public_state()[0] == b.zv.MOUNTED and not b.zv.needs_recovery(),
      "menu p + phrase: the public volume is formatted and mounted")
check(digest(PRIVATE) == priv0 and digest(TAIL) == tail0, "menu format: private partition and tail byte-identical")
check((b.st.load()["foreground"], b.st.load()["worker"]) == ("clock", "weather"),
      "menu format: the saved selection is kept")
down()
b = boot()
check(b.public[0] == b.zv.MOUNTED and run_main(), "after the format: the next boot runs the app path")
down()

# ---- public I/O failure: retry from recovery ----
case("public reads fail, then recover")
make_vendor_fat()
rp2.flaky["reads"], rp2.flaky["first"], rp2.flaky["last"] = 10 ** 6, 0, PUBLIC[1] // SECTOR - 1
b = boot()
check(b.public[0] == b.zv.UNREADABLE and not run_main(), "unreadable: recovery, no app")
rp2.flaky["reads"] = 0
b.rc.menu(read=script("r", "q"), log=lambda s: None)
check(b.zv.public_available() and public_files(VENDOR_FILES) == VENDOR_FILES,
      "unreadable cleared: menu r mounts it with every owner file")
down()

# ---- both volumes unusable ----
case("legacy private and corrupt public", private=False)
make_legacy_private()
corrupt_public()
d0 = digests()
b = boot()
check(b.private[0] == b.zs.UNMOUNTED and b.public[0] == b.zv.CORRUPT, "both unusable after the boot")
check(not run_main() and digests() == d0, "both unusable: recovery runs, no app, nothing written")
log = []
b.rc.menu(read=script("s", "no", "q"), log=log.append)
check(any(l.startswith("s: format the private volume") for l in log) and digests() == d0,
      "both unusable: the private format is offered and cancels without writing")
# Format the public volume; the legacy private volume stays untouched.
b.rc.menu(read=script("p", "ERASE PUBLIC", "q"), log=lambda s: None)
check(b.zv.public_available() and digest(PRIVATE) == d0[1] and digest(TAIL) == d0[2],
      "both unusable: format public leaves the legacy private volume and the tail byte-identical")
pub1 = digest(PUBLIC)
b.rc.menu(read=script("s", "ERASE PRIVATE", "q"), log=lambda s: None)
check(b.zs.private_state()[0] == b.zs.FORMATTED and digest(PUBLIC) == pub1,
      "both unusable: format private after confirmation keeps the public volume")
check(b.st.save("clock", None)["foreground"] == "clock", "both repaired: a selection saves")
down()
b = boot()
check(b.public[0] == b.zv.MOUNTED and b.private[0] == b.zs.MOUNTED and run_main(),
      "both repaired: the next boot runs the app path")
down()

# ---- recovery does not depend on either volume ----
case("recovery modules come from the firmware, not from a volume")
make_vendor_fat()
b = boot()
# The badge freezes these modules; here they come from the source directory.
# Neither volume holds them, so formatting either cannot remove them.
check(not any(n.startswith("zeniba") for n in b.zv.report()["public_created"]), "nothing named zeniba on public")
import zeniba_recovery  # noqa: E402
check(zeniba_recovery.__file__.startswith(sys.argv[1]),
      "zeniba_recovery is loaded from the image's module directory (%s)" % zeniba_recovery.__file__)
down()

finish("recovery_boot")
