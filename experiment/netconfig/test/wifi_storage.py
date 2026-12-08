# SPDX-License-Identifier: Apache-2.0
#
# S06 host fixture: the Wi-Fi file on the public FAT. Saves through the
# Python API and edits by a host over USB use the same /system/wifi.json.
# A save that returns is on flash; a save that fails says so and leaves the
# old or the new record; the boot reader never writes; malformed,
# unreadable and unavailable media leave the badge offline with the boot
# selection still loading. docs/network-config.md lists the cases.
import json
import os

from s06_harness import (
    NET_A, NET_B, NET_C, NET_D, PUBLIC, boot, capture, case, check, down, errno_of, finish, host_read,
    host_remove, host_write, no_secret, platform_note, ssids,
)
import s03_harness as h
import rp2

ENODEV = 19
platform_note()


def rec(selected, *nets):
    return json.dumps({"v": 1, "selected": selected,
                       "networks": [{"ssid": s, "key": k} for s, k in nets]}).encode()


# ---- absent: the boot reads, writes nothing, creates nothing ----
case("no Wi-Fi file")
b = boot()
d0 = h.digests()
log = capture()
summ = b.wf.boot_read(log)
check(summ["state"] == b.wf.ABSENT and summ["selected"] is None and b.wf.selected_config() is None,
      "absent: state absent, nothing selected (%r)" % (summ,))
check(h.digests() == d0 and host_read("wifi.json") is None and host_read("wifi.new") is None,
      "absent: the boot reader writes nothing and creates no file")
check(len(log.lines) == 1 and log.lines[0].startswith("ZenibaOS: Wi-Fi settings absent"),
      "absent: one log line (%r)" % (log.lines,))
check(b.zv.report()["wifi_file"] == "absent", "S03 report agrees: wifi_file absent")

# ---- validation: nothing written, no value echoed ----
d0 = h.digests()
bad = (("", "synthetic-passphrase"), ("x" * 33, ""), ("a\nb", ""), ("ok-ssid", "short"),
       ("ok-ssid", "x" * 64), ("ok-ssid", "ü" * 10), ("ok-ssid", "tab\tin-key"), (5, ""), ("ok-ssid", None),
       ("ok-ssid", "g" * 64))
for ssid, key in bad:
    try:
        b.wf.save(ssid, key)
        check(False, "invalid save refused")
    except ValueError as e:
        check(h.digests() == d0 and (not isinstance(key, str) or not key or key not in str(e)),
              "invalid ssid/key refused with ValueError, nothing written, value not echoed (%s)" % e)
check(b.wf.valid_ssid("é" * 16) and not b.wf.valid_ssid("é" * 17) and b.wf.valid_key(NET_D[1])
      and b.wf.valid_key("") and b.wf.valid_key("x" * 63), "SSID byte limit, raw PSK, open network and 63-char key")

# ---- a save is on flash when it returns ----
pub_before = h.digest(PUBLIC)
priv_before, tail_before = h.digest(h.PRIVATE), h.digest(h.TAIL)
summ = b.wf.save(*NET_A)
check(summ["state"] == "ok" and summ["selected"] == NET_A[0] and ssids(summ) == [NET_A[0]],
      "save returns the new summary")
check("key" not in repr(summ) and NET_A[1] not in repr(summ), "the summary carries no key")
stored = host_read("wifi.json")
check(stored is not None and json.loads(stored) == {"v": 1, "selected": NET_A[0],
                                                    "networks": [{"ssid": NET_A[0], "key": NET_A[1]}]},
      "after save() returns, a second FAT mount of the raw flash reads the new record")
check(host_read("wifi.new") is None, "no wifi.new is left after a save")
check(h.digest(PUBLIC) != pub_before and h.digest(h.PRIVATE) == priv_before and h.digest(h.TAIL) == tail_before,
      "a save writes the public partition only")
check(b.wf.selected_config() == {"ssid": NET_A[0], "key": NET_A[1]}, "selected_config() for system code")
check(b.zv.report()["wifi_file"] == "present", "S03 report: wifi_file present")
down()
b = boot()
log = capture()
summ = b.wf.boot_read(log)
check(summ["state"] == "ok" and summ["selected"] == NET_A[0] and b.writes == 0,
      "after a reboot the boot reader loads the saved network, the boot wrote nothing")
check(log.lines == ["ZenibaOS: Wi-Fi settings ok, 1 network saved, one selected (secured)"],
      "boot line has counts only (%r)" % (log.lines,))

# ---- several networks ----
b.wf.save(*NET_B)
b.wf.save(NET_C[0], NET_C[1], select=False)
b.wf.save(*NET_D)
summ = b.wf.load()
check(ssids(summ) == [NET_A[0], NET_B[0], NET_C[0], NET_D[0]] and summ["selected"] == NET_D[0],
      "four networks, the last saved one selected")
check(errno_of(b.wf.save, "zeniba-synthetic-e", "") == "ValueError", "a fifth network is refused")
b.wf.save(NET_A[0], "synthetic-passphrase-a9", select=False)
check(b.wf.load()["selected"] == NET_D[0] and json.loads(host_read("wifi.json"))["networks"][0]["key"]
      == "synthetic-passphrase-a9", "saving a known SSID replaces its key in place, selection kept")
b.wf.select(NET_C[0])
check(b.wf.load()["selected"] == NET_C[0] and b.wf.selected_config() == {"ssid": NET_C[0], "key": ""},
      "select() switches to a saved open network")
check(errno_of(b.wf.select, "not-saved") == "ValueError", "select() refuses an unknown SSID")
b.wf.forget(NET_C[0])
summ = b.wf.load()
check(summ["selected"] is None and NET_C[0] not in ssids(summ), "forgetting the selected network selects none")
b.wf.select(None)
check(b.wf.selected_config() is None, "select(None): radio off")
b.wf.forget(NET_A[0])
b.wf.forget(NET_D[0])
b.wf.select(NET_B[0])
check(ssids(b.wf.load()) == [NET_B[0]], "forget() removes networks")
down()

# ---- USB edits: released, remount, eject and reboot ----
case("USB edit through disk mode")
b = boot()
b.wf.save(*NET_A)
b.zv.release_public()  # S05's handoff before it exports the partition
check(errno_of(b.wf.save, *NET_B) == ENODEV and b.wf.load()["state"] == b.wf.UNAVAILABLE,
      "released: save() raises ENODEV and load() reports unavailable")
check(errno_of(b.wf.select, NET_A[0]) == ENODEV and errno_of(b.wf.forget, NET_A[0]) == ENODEV,
      "released: select() and forget() raise ENODEV")
# The host rewrites the file with an editor: CRLF line ends, a UTF-8 BOM and
# the name in upper case, as some hosts store it.
host_remove("wifi.json")
host_write("WIFI.JSON", b"\xef\xbb\xbf{\r\n  \"v\": 1,\r\n  \"selected\": \"%s\",\r\n  \"networks\": [\r\n"
           b"    {\"ssid\": \"%s\", \"key\": \"%s\"},\r\n    {\"ssid\": \"%s\", \"key\": \"%s\"}\r\n  ]\r\n}\r\n"
           % (NET_B[0].encode(), NET_A[0].encode(), NET_A[1].encode(), NET_B[0].encode(), NET_B[1].encode()))
b.zv.retry_public()  # remount without a reboot
summ = b.wf.load()
check(summ["state"] == "ok" and summ["selected"] == NET_B[0] and ssids(summ) == [NET_A[0], NET_B[0]],
      "remount: the host's edit (BOM, CRLF, upper-case name) loads (%s)" % (summ["reason"],))
b.zv.release_public()
host_write("WIFI.JSON", rec(NET_A[0], NET_A))
down()
b = boot()  # eject reboots
summ = b.wf.boot_read(capture())
check(summ["state"] == "ok" and summ["selected"] == NET_A[0] and b.writes == 0,
      "eject and reboot: the boot reader sees the host's second edit, nothing written")
b.wf.save(*NET_B)
check(json.loads(host_read("wifi.json"))["selected"] == NET_B[0], "a Python save after the edit replaces it")
down()

# ---- malformed: offline, file kept, explicit save replaces ----
MALFORMED = (
    ("not JSON", b"{\"v\": 1, \"networks\": [", "not JSON"),
    ("not an object", b"[1, 2]", "not a JSON object"),
    ("version 2", b'{"v": 2, "selected": null, "networks": []}', "v is not 1"),
    ("unknown field", b'{"v": 1, "selected": null, "networks": [{"ssid": "x", "password": "y"}]}',
     "unknown field"),
    ("bad key", rec(None, (NET_A[0], "short")), "key is not"),
    ("bad ssid", rec(None, ("x" * 40, "")), "ssid is not"),
    ("selected missing", rec(NET_B[0], NET_A), "selected does not name"),
    ("duplicate", rec(None, NET_A, NET_A), "repeats"),
    ("too many", rec(None, *[("n%d" % i, "") for i in range(5)]), "more than 4"),
    ("oversized", b" " * 2100 + b"{}", "larger than"),
    ("empty", b"", "not JSON"),
    ("top-level typo", b'{"v": 1, "selcted": null, "networks": []}', "unknown top-level"),
)
for name, data, why in MALFORMED:
    case("malformed: " + name)
    b = boot()
    b.zv.release_public()
    host_write("wifi.json", data)
    down()
    b = boot()
    log = capture()
    summ = b.wf.boot_read(log)
    check(summ["state"] == b.wf.MALFORMED and why in summ["reason"] and b.wf.selected_config() is None,
          "%s: malformed (%s)" % (name, summ["reason"]))
    no_secret(log.lines[0] + summ["reason"], "%s: log line and reason" % name)
    check(b.writes == 0 and host_read("wifi.json") == data, "%s: nothing written, the file is byte-identical" % name)
    check(b.st.load()["source"] in ("saved", "default") and not b.zv.needs_recovery(),
          "%s: the boot selection still loads and the public volume stays usable" % name)
    if name == "unknown field":
        b.wf.save(*NET_A)
        check(b.wf.load()["state"] == "ok" and ssids(b.wf.load()) == [NET_A[0]],
              "%s: an explicit save replaces the malformed file" % name)
    down()

# ---- unreadable: retried, then reported; a save does not overwrite ----
case("transient read failure")
b = boot()
b.wf.save(*NET_A)
pub_root = PUBLIC[0] // h.SECTOR
rp2.flaky["reads"], rp2.flaky["first"], rp2.flaky["last"] = 2, pub_root, pub_root + PUBLIC[1] // h.SECTOR - 1
summ = b.wf.load()
check(summ["state"] == "ok" and rp2.flaky["hits"] >= 1, "two failed reads are retried (%d hits)" % rp2.flaky["hits"])
rp2.flaky["reads"], rp2.flaky["hits"] = 0, 0
# Persistent failure of the file's data only: the blocks whose failure
# makes the file unreadable while its directory entry still reads.
data_blocks = set()
for blk in range(pub_root, pub_root + 64):
    rp2.fail_status.add(blk)
    if b.wf.load()["state"] != "ok" and errno_of(os.stat, b.wf.WIFI_FILE) is None:
        data_blocks.add(blk)
    rp2.fail_status.discard(blk)
for blk in data_blocks:
    rp2.fail_status.add(blk)
d0 = h.digests()
summ = b.wf.load()
check(data_blocks and summ["state"] in (b.wf.UNREADABLE,), "persistent read errors: unreadable (%s)" % summ["reason"])
check(errno_of(b.wf.save, *NET_B) is not None and h.digests() == d0,
      "save() over an unreadable file raises and writes nothing")
rp2.fail_status.clear()
check(b.wf.load()["selected"] == NET_A[0], "when the errors clear the saved network loads")
down()

# ---- unavailable: a corrupt public volume ----
case("corrupt public volume")
b = boot()
b.wf.save(*NET_A)
down()
for i in range(0, 4 * h.SECTOR, 7):
    rp2.FLASH[PUBLIC[0] + i] = 0xA5
b = boot()
log = capture()
summ = b.wf.boot_read(log)
check(summ["state"] == b.wf.UNAVAILABLE and b.writes == 0, "corrupt public: unavailable, nothing written")
check(errno_of(b.wf.save, *NET_B) == ENODEV and b.st.load()["source"] in ("saved", "default"),
      "corrupt public: save() raises ENODEV; the private selection still loads")
down()

# ---- refused writes: the error surfaces, old or new remains ----
case("refused writes")
b = boot()
b.wf.save(*NET_A)
base = bytes(rp2.FLASH)
outcomes = []
for after in range(0, 40):
    rp2.FLASH[:] = base
    b = boot()
    refused0 = rp2.counts["refused"]
    rp2.refuse["after"], rp2.refuse["count"] = after, 1000
    try:
        b.wf.save(*NET_B)
        raised = None
    except OSError as e:
        raised = e.errno
    refused = rp2.counts["refused"] - refused0
    rp2.refuse["count"] = 0
    same = b.wf.load()
    down()
    b = boot()
    summ = b.wf.load()
    sel = summ["selected"] if summ["state"] == "ok" else summ["state"]
    shown = "old" if sel == NET_A[0] else "new" if sel == NET_B[0] else sel
    if raised is None:
        check(sel == NET_B[0] and refused == 0, "refused after %d: save returned only when nothing was refused" % after)
        outcomes.append("%d:ok" % after)
        down()
        break
    check(raised in (5, 16), "refused after %d: save() raised %r" % (after, raised))
    check(sel in (NET_A[0], NET_B[0]) or b.zv.needs_recovery(),
          "refused after %d: reboot loads the old or the new network, or sends to recovery (%s)" % (after, shown))
    outcomes.append("%d:%s" % (after, shown))
    if not b.zv.needs_recovery():
        b.wf.save(*NET_B)
        check(b.wf.load()["selected"] == NET_B[0], "refused after %d: the retry succeeds" % after)
    down()
print("refused-write outcomes: " + " ".join(outcomes))

# ---- power lost at every erase and program of a save ----
case("power cut sweep")
b = boot()
b.st.save("clock", None)
b.wf.save(*NET_A)
base = bytes(rp2.FLASH)
down()
for partial in (False, True):
    outcomes = []
    for k in range(200):
        rp2.FLASH[:] = base
        b = boot()
        rp2.cut["after"], rp2.cut["partial"], rp2.cut["hits"] = k, partial, 0
        try:
            b.wf.save(*NET_B)
            ok = True
        except OSError:
            ok = False
        hit = rp2.cut["hits"] > 0
        rp2.cut["after"] = -1
        down()
        b = boot()
        if b.zv.needs_recovery():
            got = "recovery"
        else:
            summ = b.wf.load()
            got = ("old" if summ["selected"] == NET_A[0] else "new" if summ["selected"] == NET_B[0]
                   else summ["state"])
            if summ["state"] == "ok" and summ["source"] == "wifi.new":
                got += "(wifi.new)"
        tag = "%d%s" % (k, "h" if partial else "")
        if not hit:
            check(ok and got == "new", "%s: no cut, the save completes" % tag)
            outcomes.append(tag + ":no cut")
            down()
            break
        check(not ok, "%s: a cut save raises" % tag)
        # A whole erase or program that is cut never happens: the record
        # survives. A half-done one is a torn sector, which FAT cannot
        # survive in a directory or FAT sector: recovery is offered then.
        allowed = ("old", "new", "recovery") if partial else ("old", "new")
        check(got.split("(")[0] in allowed,
              "%s: after the cut the reboot loads the old or the new network%s (%s)"
              % (tag, " or offers recovery" if partial else "", got))
        check(b.writes == 0, "%s: the reboot wrote nothing" % tag)
        check(b.st.load()["source"] == "saved", "%s: the private boot selection still loads" % tag)
        if got != "recovery":
            b.wf.save(*NET_B)
            down()
            b = boot()
            check(b.wf.load()["selected"] == NET_B[0], "%s: the next save succeeds and survives a reboot" % tag)
        outcomes.append(tag + ":" + got)
        down()
    print("cut outcomes%s: %s" % (" (half done)" if partial else "", " ".join(outcomes)))

# ---- an interrupted rename leaves wifi.new, which the reader takes ----
case("only wifi.new")
b = boot()
b.wf.save(*NET_A)
b.zv.release_public()
host_remove("wifi.json")
host_write("wifi.new", rec(NET_B[0], NET_A, NET_B))
down()
b = boot()
summ = b.wf.boot_read(capture())
check(summ["state"] == "ok" and summ["source"] == "wifi.new" and summ["selected"] == NET_B[0] and b.writes == 0,
      "wifi.json missing, wifi.new complete: the reader takes wifi.new and writes nothing")
b.wf.save(NET_A[0], NET_A[1], select=False)
check(host_read("wifi.new") is None and json.loads(host_read("wifi.json"))["selected"] == NET_B[0],
      "the next save commits wifi.json from it and leaves no wifi.new")
down()

# ---- starting from wifi.new alone: failed and repeated saves keep a record ----
# wifi.json is absent and wifi.new holds the only record, as a save cut
# between the removal and the rename leaves it. Every operation is refused
# from its k-th flash operation on, then retried on the same mount with
# refusals from the j-th on, then the badge reboots. Refusals and cuts of
# whole operations must leave a complete record, the old or the new one;
# only a half-done (torn) sector may send the volume to recovery.
OLD_KEY = (NET_A[0], [NET_A[0], NET_B[0]])
OPS = (
    ("save", lambda wf: wf.save(*NET_C), (NET_C[0], [NET_A[0], NET_B[0], NET_C[0]])),
    ("select", lambda wf: wf.select(NET_B[0]), (NET_B[0], [NET_A[0], NET_B[0]])),
    ("forget", lambda wf: wf.forget(NET_A[0]), (None, [NET_B[0]])),
)


def fallback_start():
    case("only wifi.new, the starting point of the sweeps")
    b = boot()
    b.st.save("clock", None)
    b.wf.save(*NET_A)
    b.zv.release_public()
    host_remove("wifi.json")
    host_write("wifi.new", rec(NET_A[0], NET_A, NET_B))
    down()
    b = boot()
    summ = b.wf.load()
    check(summ["source"] == "wifi.new" and (summ["selected"], ssids(summ)) == OLD_KEY,
          "start: wifi.json absent, the record only in wifi.new")
    down()
    return bytes(rp2.FLASH)


def classify(b, new_key):
    if b.zv.needs_recovery():
        return "recovery"
    summ = b.wf.load()
    if summ["state"] != "ok":
        return summ["state"]
    key = (summ["selected"], ssids(summ))
    return "old" if key == OLD_KEY else "new" if key == new_key else "other"


def attempt(op, b):
    """True if the operation returned, False if it raised OSError, "done"
    if it found the change already made (forget of a forgotten network)."""
    try:
        op(b.wf)
        return True
    except OSError:
        return False
    except ValueError:
        return "done"


def refused(after):
    rp2.refuse["after"], rp2.refuse["count"], rp2.refuse["partial"] = after, 1000, False


start = fallback_start()
for name, op, new_key in OPS:
    singles, pairs, runs = [], 0, 0
    for k in range(60):
        rp2.FLASH[:] = start
        b = boot()
        refused(k)
        first = attempt(op, b)
        rp2.refuse["count"] = 0
        down()
        b = boot()
        got = classify(b, new_key)
        runs += 1
        if first is True:
            check(got == "new", "%s from wifi.new alone: with nothing refused it completes (%s)" % (name, got))
            singles.append("%d:ok" % k)
            down()
            break
        check(got in ("old", "new"), "%s refused from op %d: the reboot loads a complete record (%s)" % (name, k, got))
        again = attempt(op, b)
        down()
        b = boot()
        check(again in (True, "done") and classify(b, new_key) == "new",
              "%s refused from op %d: a retry after the reboot completes and survives another" % (name, k))
        singles.append("%d:%s" % (k, got))
        down()
        # The same failure, then a retry on the same mount refused from op j.
        for j in range(60):
            rp2.FLASH[:] = start
            b = boot()
            refused(k)
            attempt(op, b)
            refused(j)
            second = attempt(op, b)
            rp2.refuse["count"] = 0
            down()
            b = boot()
            got2 = classify(b, new_key)
            runs += 1
            pairs += 1
            if second in (True, "done"):
                check(got2 == "new", "%s refused from op %d, retried: a retry that returns is on flash (%s)"
                      % (name, k, got2))
                down()
                break
            check(got2 in ("old", "new"), "%s refused from op %d, retry refused from op %d: the reboot loads a "
                  "complete record (%s)" % (name, k, j, got2))
            down()
    print("%s from wifi.new alone, refused from op k: %s (%d retry pairs, %d reboots)"
          % (name, " ".join(singles), pairs, runs))

for partial in (False, True):
    outcomes = []
    for k in range(60):
        rp2.FLASH[:] = start
        b = boot()
        rp2.cut["after"], rp2.cut["partial"], rp2.cut["hits"] = k, partial, 0
        first = attempt(OPS[0][1], b)
        hit = rp2.cut["hits"] > 0
        rp2.cut["after"] = -1
        down()
        b = boot()
        got = classify(b, OPS[0][2])
        tag = "%d%s" % (k, "h" if partial else "")
        if not hit:
            check(first is True and got == "new", "%s: save from wifi.new alone, no cut, completes" % tag)
            outcomes.append(tag + ":no cut")
            down()
            break
        allowed = ("old", "new", "recovery") if partial else ("old", "new")
        check(got in allowed, "%s: save from wifi.new alone cut: the reboot loads %s (%s)"
              % (tag, "a complete record or offers recovery" if partial else "a complete record", got))
        check(b.writes == 0 and b.st.load()["source"] == "saved",
              "%s: the reboot wrote nothing and the private selection loads" % tag)
        if got != "recovery":
            check(attempt(OPS[0][1], b) in (True, "done"), "%s: the next save succeeds" % tag)
        outcomes.append(tag + ":" + got)
        down()
    print("save from wifi.new alone, cut outcomes%s: %s" % (" (half done)" if partial else "", " ".join(outcomes)))

finish("wifi_storage")
