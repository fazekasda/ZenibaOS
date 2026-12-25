# SPDX-License-Identifier: Apache-2.0
"""Compares two records of simrecord.py step by step (task E21).

A step is ``agreed``, ``different`` with both values, or ``not comparable``
with the reason. A line or a value that only one side has is a difference. What
RULES take away or change is counted and named in the report, and so is
every part that a step does not compare. Screens are judged by a person and
never make a step agreed.
"""

import difflib
import re

import simsteps

AGREED = "agreed"
DIFFERENT = "different"
NOT_COMPARABLE = "not comparable"

# (name, why, pattern, replacement), on every console line.
RULES = (
    ("time of day", "the person at the badge is slower than the emulator's buttons",
     re.compile(r"(?<=time settings )\d\d:\d\d"), "HH:MM"),
    ("free memory in the Home line", "it depends on when the garbage collector ran",
     re.compile(r"(?<= )free=\d+ alloc=\d+"), "free=N alloc=N"),
    ("serial number", "each chip has its own", re.compile(r"\b[0-9a-fA-F]{16}\b"), "SERIAL"),
)
# Values of the state that are shown and not compared.
FREE_VALUES = {"free memory": "it depends on when the garbage collector ran"}


class OtherImage(ValueError):
    """The records are of different images."""


def normalise(line, used):
    for name, _, pattern, new in RULES:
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


ABSENT = "(absent)"


def _values(kind, a, b, used):
    out = []
    a, b = flat(a), flat(b)
    for key in sorted(set(a) | set(b)):
        if key in FREE_VALUES:
            used[key] = used.get(key, 0) + 1
            # A side without the value at all is still a difference.
            if (key in a) == (key in b):
                continue
        if a.get(key, ABSENT) != b.get(key, ABSENT):
            out.append(("%s: %s" % (kind, key), a.get(key, ABSENT), b.get(key, ABSENT)))
    return out


def _console(a, b, used):
    out = []
    for part in list(a) + [p for p in b if p not in a]:
        if part not in a or part not in b:
            out.append(("console, " + part, a.get(part, ABSENT), b.get(part, ABSENT)))
            continue
        x, y = [[normalise(line, used) for line in lines] for lines in (a[part], b[part])]
        for op, i, j, k, m in difflib.SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
            if op != "equal":
                out.append(("console, " + part, x[i:j] or ABSENT, y[k:m] or ABSENT))
    return out


def side_names(a, b):
    if a["side"] == b["side"]:
        return "%s (first)" % a["side"], "%s (second)" % b["side"]
    return a["side"], b["side"]


def compare(a, b):
    """One dict for each step that a record has or could have: id, verdict,
    differences [(where, a, b)], reasons, rules and screens. Raises OtherImage."""
    for key in ("uf2_sha256", "flash_sha256", "version", "machine"):
        x, y = a["image"].get(key), b["image"].get(key)
        if x != y or not x:
            raise OtherImage("%s: %s has %s, %s has %s" % (key, a["side"], x, b["side"], y))
    names = side_names(a, b)
    known = [s.id for s in simsteps.STEPS]
    ids = known + sorted((set(a["steps"]) | set(b["steps"])) - set(known))
    results = []
    for id in ids:
        step = simsteps.BY_ID.get(id)
        x, y, used = a["steps"].get(id), b["steps"].get(id), {}
        differences, reasons = [], list(step.not_compared) if step else []
        if x is None and y is None:
            verdict = NOT_COMPARABLE
            reasons = ["recorded on neither side"]
        elif x is None or y is None:
            verdict = DIFFERENT
            differences = [("the step", ABSENT if x is None else "recorded", ABSENT if y is None else "recorded")]
        else:
            if x.get("stopped") or y.get("stopped"):
                differences.append(("the recording stopped", x.get("stopped", "no"), y.get("stopped", "no")))
            differences += _console(x["console"], y["console"], used)
            differences += _values("read back", x["state"], y["state"], used)
            differences += _values("found", x["facts"], y["facts"], used)
            verdict = DIFFERENT if differences else AGREED
            if not differences and not any(x["console"].values()) and not x["state"] and not x["facts"]:
                verdict, reasons = NOT_COMPARABLE, reasons + ["nothing was recorded to compare"]
        results.append({"id": id, "title": step.title if step else "a step that this program does not know",
                        "verdict": verdict, "differences": differences, "reasons": reasons, "rules": used,
                        "judged": [j for s in (x, y) if s for j in s.get("judged", [])],
                        "aside": {name: {p: len(v) for p, v in s.get("console not compared", {}).items()}
                                  for name, s in zip(names, (x, y)) if s and s.get("console not compared")},
                        "notes": {name: s["notes"] for name, s in zip(names, (x, y)) if s and s.get("notes")}})
    return results


def _cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def _value(value):
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return ["      " + v for v in value]
    return ["      %r" % (value,) if not isinstance(value, str) else "      " + value]


def report(a, b, results):
    names = side_names(a, b)
    out = ["# Comparison: %s and %s" % names, "", "UF2 SHA-256 `%s`, version `%s`. Both sides read the "
           "firmware back from the flash, and it is this file." % (a["image"]["uf2_sha256"], a["image"]["version"]), ""]
    counts = {v: sum(1 for r in results if r["verdict"] == v) for v in (AGREED, DIFFERENT, NOT_COMPARABLE)}
    out += ["%d agreed, %d different, %d not comparable." % tuple(counts.values()), "",
            "| Step | What | Console and saved data | Screens, by a person | Not compared |",
            "| --- | --- | --- | --- | --- |"]
    for r in results:
        out.append("| %s | %s | %s | %s | %s |" % tuple(_cell(v) for v in (
            r["id"], r["title"], r["verdict"], "; ".join(r["judged"]) or "not judged", " ".join(r["reasons"]))))
    for r in results:
        if r["differences"]:
            out += ["", "## %s: different" % r["id"], ""]
            for where, x, y in r["differences"]:
                out += ["- %s" % where, "", "      %s:" % names[0]] + _value(x) + ["      %s:" % names[1]] + _value(y) + [""]
    out += ["", "## What was not compared as it is", ""]
    why = dict({name: text for name, text, _, _ in RULES}, **FREE_VALUES)
    for name, text in why.items():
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
