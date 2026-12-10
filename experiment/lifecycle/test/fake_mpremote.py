#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A stand-in for `mpremote connect DEV ...` over a local directory, for the
bench.sh test. FAKE_BADGE names the directory that plays the LittleFS root.
FAKE_FAULT makes one operation fail or corrupt:

    fail:cp-from:/name   download of /name fails
    fail:cp-to:/name     upload to /name fails
    corrupt:cp-to:/name  upload to /name stores other bytes
    fail:rm:/name        deleting /name fails
    corrupt-first:cp-from:/name
                         the first download of /name in FAKE_STATE's
                         lifetime gets an extra byte (or an extra file for
                         a directory); later downloads are good
"""

import os
import shutil
import sys

root = os.environ["FAKE_BADGE"]
fault = os.environ.get("FAKE_FAULT", "")


def badge(path):
    assert path.startswith(":/"), path
    return os.path.join(root, path[2:])


def faulty(kind, path):
    return fault in ("fail:%s:%s" % (kind, path[1:]), "corrupt:%s:%s" % (kind, path[1:]))


def main(argv):
    if argv[:1] != ["connect"] or len(argv) < 3:
        sys.exit("fake mpremote: unexpected %r" % argv)
    cmd, args = argv[2], argv[3:]
    if cmd == "exec":
        assert "os.listdir('/')" in args[0]
        names = os.listdir(root)
        if "vfs.mount()" in args[0]:
            # FAKE_MOUNTS names root entries that stand for mount points.
            mounts = [m for m in os.environ.get("FAKE_MOUNTS", "").split(",") if m]
            names = [n for n in names if n not in mounts]
        print(repr(sorted(names)))
        return 0
    if cmd == "cp":
        args = [a for a in args if a not in ("-r", "-f")]
        src, dst = args
        if src.startswith(":"):
            if faulty("cp-from", src):
                return 1
            target = os.path.join(dst, os.path.basename(src[2:])) if dst.endswith("/") else dst
            if os.path.isdir(badge(src)):
                shutil.copytree(badge(src), target)
            else:
                shutil.copyfile(badge(src), target)
            if fault == "corrupt-first:cp-from:%s" % src[1:]:
                marker = os.path.join(os.environ["FAKE_STATE"], "corrupted")
                if not os.path.exists(marker):
                    open(marker, "w").close()
                    if os.path.isdir(target):
                        open(os.path.join(target, "stray"), "w").close()
                    else:
                        with open(target, "ab") as f:
                            f.write(b"!")
        else:
            if fault == "fail:cp-to:%s" % dst[1:]:
                return 1
            shutil.copyfile(src, badge(dst))
            if fault == "corrupt:cp-to:%s" % dst[1:]:
                with open(badge(dst), "ab") as f:
                    f.write(b"!")
        print("cp %s %s" % (src, dst))
        return 0
    if cmd == "rm":
        recursive = "-r" in args
        path = [a for a in args if a != "-r"][0]
        if faulty("rm", path):
            return 1
        if recursive and os.path.isdir(badge(path)):
            shutil.rmtree(badge(path))
        else:
            os.remove(badge(path))
        return 0
    sys.exit("fake mpremote: unknown command %s" % cmd)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
