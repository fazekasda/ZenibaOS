# SPDX-License-Identifier: Apache-2.0
"""Compares two records of simrecord.py step by step (task E21).

``agreed``          both sides are the same, and both show what the step must show
``same failure``    both sides are the same, and both miss something that the step
                    must show (simsteps.EXPECT) or show a crash
``different``       a line or a value differs or is on one side only, or only one
                    side misses something
``not comparable``  neither side has a record of the step

What RULES take away or change is counted and named in the report, and so is
every part that a step does not compare. A person judges the screens. That
changes no verdict, but a "no" is counted in the headline, and the comparison
is then not clean.
"""

import difflib
import re

import simsteps

AGREED = "agreed"
SAME_FAILURE = "same failure"
DIFFERENT = "different"
NOT_COMPARABLE = "not comparable"
VERDICTS = (AGREED, SAME_FAILURE, DIFFERENT, NOT_COMPARABLE)

# (name, why, pattern, replacement), on the console lines that match.
RULES = (
    ("time of day", "the person at the badge is slower than the emulator's buttons",
     re.compile(r"(?<=^ZenibaOS: time settings )\d\d:\d\d"), "HH:MM"),
    ("free memory in the Home line", "it depends on when the garbage collector ran",
     re.compile(r"(?<=^ZenibaOS: procman: Home )(gen=\d+ queued=\d+) free=\d+ alloc=\d+"), r"\1 free=N alloc=N"),
)
SERIAL = ("serial number", "each chip has its own. Only the side's own number is replaced")
# Values of the state that are shown and not compared.
FREE_VALUES = {"free memory": "it depends on when the garbage collector ran"}
ABSENT = simsteps.ABSENT


class OtherImage(ValueError):
    """The records are of different images."""


def rules_for(record):
    """RULES, and the rule for this side's own serial number."""
    serial = record.get("serial")
    if not serial:
        return RULES
    return RULES + (SERIAL + (re.compile(r"(?<![0-9a-fA-F])%s(?![0-9a-fA-F])" % re.escape(serial), re.I), "SERIAL"),)


def normalise(line, rules, used):
    for name, _, pattern, new in rules:
        line, n = pattern.subn(new, line)
        if n:
            used[name] = used.get(name, 0) + n
    return line


def flat(value, name=""):
    """{path: value} of nested dicts. Lists stay whole."""
    if not isinstance(value, dict) or (name and not value):
        return {name: value}
    out = {}
    for key, inner in value.items():
        out.update(flat(inner, "%s / %s" % (name, key) if name else str(key)))
    return out


def _values(kind, a, b, used):
    out = []
    a, b = flat(a), flat(b)
    for key in sorted(set(a) | set(b)):
        if key in FREE_VALUES:
            used[key] = used.get(key, 0) + 1
            # A side without the value at all is still a difference.
            if (key in a) == (key in b):
                continue
        # 1 and True are two values.
        if repr(a.get(key, ABSENT)) != repr(b.get(key, ABSENT)):
            out.append(("%s: %s" % (kind, key), a.get(key, ABSENT), b.get(key, ABSENT)))
    return out


def _console(a, b, rules, used):
    out = []
    for part in list(a) + [p for p in b if p not in a]:
        if part not in a or part not in b:
            out.append(("console, " + part, a.get(part, ABSENT), b.get(part, ABSENT)))
            continue
        x, y = [[normalise(line, r, used) for line in lines] for lines, r in zip((a[part], b[part]), rules)]
        for op, i, j, k, m in difflib.SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
            if op != "equal":
                out.append(("console, " + part, x[i:j] or ABSENT, y[k:m] or ABSENT))
    return out


# ---- what a step must show ----


def packages(state):
    """The folders in /system/apps, or None if the files were not read."""
    files = state.get("public files")
    if not isinstance(files, dict):
        return None
    prefix = "/system/apps/"
    return sorted({x[len(prefix):].split("/")[0] for x in files if x.startswith(prefix) and x != prefix})


def exception(lines, i):
    """The exception of the traceback that begins in line i: the first line
    below it that is not indented. The line itself if there is none."""
    return next((x for x in lines[i + 1:] if x.strip() and not x[0].isspace()), lines[i])


def crashes(lines, allowed=(), answers=()):
    """The lines that say that something crashed. A traceback counts by its
    exception. `answers` are the lines where the tracebacks begin that answer
    the recorder's own Ctrl-C."""
    out = []
    for i, line in enumerate(lines):
        if not any(re.search(x, line) for x in simsteps.CRASHES):
            continue
        if re.search(simsteps.CRASHES[0], line):
            line = exception(lines, i)
            name = line.split(":")[0].strip()
            if name in allowed or (name == simsteps.CTRL_C and i in answers):
                continue
        out.append(line)
    return out


def _unwanted(id, record):
    """What no step may show, in all lines that were kept: a crash, and the
    Wi-Fi key of H8.6."""
    out, named = [], tuple(simsteps.EXPECT[id].get("crashes", ()))
    for kind in ("console", "console not compared"):
        for part, lines in record[kind].items():
            answers = record.get("answers to Ctrl-C", {}).get(part, ()) if kind != "console" else ()
            what = "%s, %s" % (kind, part)
            found = crashes(lines, named, answers)
            if found:
                out.append((what, "no crash", found))
            # Joined, so that a line break inside of it hides nothing.
            if simsteps.WIFI_KEY in "".join(lines):
                out.append((what, "no Wi-Fi key", "the key is in it"))
    return out


def missed(id, record):
    """[(what, wanted, found)]: what the step must show and this record does
    not. A step without an entry in EXPECT misses that."""
    if id not in simsteps.EXPECT:
        return [("what this step must show", "an entry in EXPECT", "none")]
    want, out = simsteps.EXPECT[id], []

    def value(what, wanted, found):
        allowed = wanted if isinstance(wanted, simsteps.ANY) else (wanted,)
        if repr(found) not in [repr(x) for x in allowed]:
            out.append((what, " or ".join(repr(x) for x in allowed), found))

    if record.get("stopped"):
        out.append(("the step", "it ends", "stopped: " + record["stopped"]))
    for part, patterns in want.get("console", {}).items():
        lines = record["console"].get(part)
        if lines is None:
            out.append(("console, " + part, "it was recorded", ABSENT))
            continue
        for pattern in patterns:
            if not any(re.search(pattern, line) for line in lines):
                out.append(("console, " + part, "a line like " + pattern, "no such line"))
    planned = {"port closed: " + part: n for part, n in simsteps.restarts(id).items()}
    for name in planned | {x: 0 for x in record["facts"] if x.startswith("port closed: ") and x not in planned}:
        value("found: " + name, planned.get(name, 0), record["facts"].get(name, ABSENT))
    for name, wanted in want.get("facts", {}).items():
        value("found: " + name, wanted, record["facts"].get(name, ABSENT))
    if "state" in want:
        state = dict(flat(record["state"]), packages=packages(record["state"]))
        for name, wanted in want["state"].items():
            value("read back: " + name, wanted, state.get(name, ABSENT))
        for name in ("public files", "private files"):
            if not isinstance(record["state"].get(name), dict):
                out.append(("read back: " + name, "the files", record["state"].get(name, ABSENT)))
    value("screens", want.get("looks", 0) + len(simsteps.WALKS.get(id, ())), len(record["screens"]))
    return out + _unwanted(id, record)


# ---- the comparison ----


def side_names(a, b):
    if a["side"] == b["side"]:
        return "%s (first)" % a["side"], "%s (second)" % b["side"]
    return a["side"], b["side"]


def _judged(names, steps):
    """[(side, number, button, what it shows, the person's answer)]"""
    return [(name, n, x["button"], x["shows"], x["judged"]) for name, step in zip(names, steps) if step
            for n, x in enumerate(step["screens"], 1) if x.get("judged")]


def compare(a, b):
    """One dict for each step that a record has or could have. Raises
    OtherImage."""
    for key in ("uf2_sha256", "flash_sha256", "version", "machine"):
        x, y = a["image"].get(key), b["image"].get(key)
        if x != y or not x:
            raise OtherImage("%s: %s has %s, %s has %s" % (key, a["side"], x, b["side"], y))
    names = side_names(a, b)
    rules = rules_for(a), rules_for(b)
    known = [s.id for s in simsteps.STEPS]
    ids = known + sorted((set(a["steps"]) | set(b["steps"])) - set(known))
    results = []
    for id in ids:
        step = simsteps.BY_ID.get(id)
        x, y, used = a["steps"].get(id), b["steps"].get(id), {}
        differences, failures, reasons = [], [], list(step.not_compared) if step else []
        if x is None and y is None:
            verdict = NOT_COMPARABLE
            reasons = ["recorded on neither side"]
        elif x is None or y is None:
            verdict = DIFFERENT
            differences = [("the step", ABSENT if x is None else "recorded", ABSENT if y is None else "recorded")]
        else:
            if x.get("stopped") or y.get("stopped"):
                differences += _values("the recording", {"stopped": x.get("stopped", "no")},
                                       {"stopped": y.get("stopped", "no")}, used)
            differences += _console(x["console"], y["console"], rules, used)
            differences += _values("read back", x["state"], y["state"], used)
            differences += _values("found", x["facts"], y["facts"], used)
            differences += _values("screens", {"number": len(x["screens"])}, {"number": len(y["screens"])}, used)
            verdict = DIFFERENT if differences else AGREED
        misses = [missed(id, s) if s is not None else [] for s in (x, y)]
        for name, found in zip(names, misses):
            failures += [(name,) + m for m in found]
        if verdict == AGREED and failures:
            # Lines that are not compared can fail on one side only.
            one, two = [{m[:2] for m in found} for found in misses]
            verdict = SAME_FAILURE if one == two else DIFFERENT
            differences = [("only one side misses it: " + what, ABSENT if m in one else wanted,
                            ABSENT if m in two else wanted) for m in sorted(one ^ two) for what, wanted in (m,)]
        results.append({
            "id": id, "title": step.title if step else "a step that this program does not know", "verdict": verdict,
            "differences": differences, "failures": failures, "reasons": reasons, "rules": used,
            "judged": _judged(names, (x, y)),
            "replaced": [(name, old) for name, r in zip(names, (a, b)) for old in r.get("replaced", {}).get(id, [])],
            "aside": {name: {p: len(v) for p, v in s["console not compared"].items()}
                      for name, s in zip(names, (x, y)) if s and s.get("console not compared")},
            "notes": {name: s["notes"] for name, s in zip(names, (x, y)) if s and s.get("notes")}})
    return results


def refused(results):
    """The screens to which a person said no."""
    return [(r["id"],) + j for r in results for j in r["judged"] if j[-1] != "same"]


def clean(results):
    """Every step agreed and nobody said no to a screen."""
    return all(r["verdict"] == AGREED for r in results) and not refused(results)


# ---- the report ----


def _cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def _value(value):
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        return ["      " + v for v in value]
    return ["      %r" % (value,) if not isinstance(value, str) else "      " + value]


def _screens(judged):
    if not judged:
        return "not judged"
    bad = [j for j in judged if j[-1] != "same"]
    text = "%d as on the sheet" % (len(judged) - len(bad))
    return text + "".join("; screen %d %s" % (n, answer) for _, n, _, _, answer in bad)


def _old(id, name, step):
    """One line for an attempt that a later one replaced."""
    misses = missed(id, step)
    text = "- %s, %s: " % (id, name) + ("stopped: %s. " % step["stopped"] if step.get("stopped") else "it ended. ")
    text += "It missed %d of what the step must show" % len(misses)
    return text + "".join("; %s: %s" % (what, found) for what, _, found in misses) + "".join(
        "; screen %d %s" % (n, x["judged"]) for n, x in enumerate(step["screens"], 1)
        if x.get("judged", "same") != "same")


def report(a, b, results):
    names = side_names(a, b)
    image = a["image"]
    out = ["# Comparison: %s and %s" % names, "", "UF2 SHA-256 `%s`, version `%s`." % (
        image["uf2_sha256"], image["version"]), ""]
    ranges = ", ".join("0x%08x to 0x%08x" % tuple(r) for r in image.get("flash_ranges", [])) or "not recorded"
    out += ["Read back from the flash on both sides and equal to the UF2: %s. Left out: the block at 0x10ffff00, which"
            " picotool adds for the erratum RP2350-E10 and which is no part of the image. The rest of the flash is not"
            " checked." % ranges, ""]
    counts = [(sum(1 for r in results if r["verdict"] == v), v) for v in VERDICTS]
    out += ["**%s.**" % ", ".join("%d %s" % c for c in counts), "",
            "Screens to which the person said no: %d. Attempts that a later one replaced: %d. Stops: %d." % (
                len(refused(results)), sum(len(r["replaced"]) for r in results),
                len(a.get("stops", [])) + len(b.get("stops", []))), "",
            "| Step | What | Console and saved data | Screens, by a person | Not compared |",
            "| --- | --- | --- | --- | --- |"]
    for r in results:
        out.append("| %s | %s | %s | %s | %s |" % tuple(_cell(v) for v in (
            r["id"], r["title"], r["verdict"], _screens(r["judged"]), " ".join(r["reasons"]))))
    for r in results:
        if r["differences"]:
            out += ["", "## %s: different" % r["id"], ""]
            for where, x, y in r["differences"]:
                out += ["- %s" % where, "", "      %s:" % names[0]] + _value(x)
                out += ["      %s:" % names[1]] + _value(y) + [""]
        if r["failures"]:
            out += ["", "## %s: what the step must show and did not" % r["id"], ""]
            out += ["- %s, %s: must be %s, is `%s`" % (name, what, wanted, _cell(found))
                    for name, what, wanted, found in r["failures"]]
    if refused(results):
        out += ["", "## Screens to which the person said no", ""]
        out += ["- %s, %s, screen %d%s, \"%s\": %s" % (id, name, n, ", after %s" % button.upper() if button else "", shows,
                                                      answer) for id, name, n, button, shows, answer in refused(results)]
    replaced = [_old(r["id"], name, old) for r in results for name, old in r["replaced"]]
    if replaced:
        out += ["", "## Attempts that a later one replaced", ""] + replaced
    stops = ["- %s, %s" % (name, stop) for name, r in zip(names, (a, b)) for stop in r.get("stops", [])]
    if stops:
        out += ["", "## Stops of the recorder", ""] + stops
    out += ["", "## What was not compared as it is", ""]
    why = [(rule[0], rule[1]) for rule in RULES] + [SERIAL] + list(FREE_VALUES.items())
    for name, text in why:
        where = ["%s (%d)" % (r["id"], r["rules"][name]) for r in results if name in r["rules"]]
        out.append("- %s: %s. Used in: %s." % (name, text, ", ".join(where) or "no step"))
    for r in results:
        for side, parts in r["aside"].items():
            out += ["- %s, console lines of the %s that are only kept in its record: %s." % (
                r["id"], side, ", ".join("%s (%d)" % x for x in parts.items()))]
    noted = [(r["id"], r["notes"]) for r in results if r["notes"]]
    if noted:
        out += ["", "## Notes of the steps, not compared", ""]
        out += ["- %s, %s: `%s`" % (id, side, _cell(notes)) for id, both in noted for side, notes in both.items()]
    return "\n".join(out) + "\n"
