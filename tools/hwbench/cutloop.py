# SPDX-License-Identifier: Apache-2.0
"""The power-cut save loop for bench step H8.01.

The badge runs without its battery. The code from :func:`loop_code`
saves a boot selection in a loop, alternating between pairs of package
names, while the operator pulls the USB cable at a random moment. After
each cut the badge boots, :func:`check_code` runs on the new boot and
:func:`judge` decides whether the saved selection is one the loop could
have produced: the pair whose save was printed last, or the pair whose
save was under way when the power went (its print was lost with the cut).

:func:`parse_start`, :func:`parse_saved` and :func:`parse_check` turn
the console lines into data; a cut can tear the last line, so lines
that do not match completely are ignored.

Python 3 standard library only. No I/O, no hardware.
"""

import ast
import re

__all__ = [
    "PAIRS",
    "loop_code",
    "check_code",
    "parse_start",
    "parse_saved",
    "parse_check",
    "judge",
    "summarize",
]

#: The two boot selections the loop alternates between.
PAIRS = (("clock", None), ("clock", "minutely"))

_START = re.compile(
    r"^CUTLOOP start cut=(\d+) foreground=(.+?) worker=(.+?) source=(.*)$"
)
_SAVED = re.compile(r"^CUTLOOP saved cut=(\d+) n=(\d+) pair=(\d+) us=(\d+)$")
_SEL = re.compile(
    r"^CUTCHECK selection foreground=(.+?) worker=(.+?) source=(\S+) reason=(.*)$"
)
_PRIVATE = re.compile(r"^CUTCHECK private=(.*)$")
_ROOT = re.compile(r"^CUTCHECK root=(\[.*\])$")
_RESTARTED = re.compile(r"^CUTCHECK restarted=([01])$")

_LOOP = """\
import time
import _zeniba_board as b
import zeniba_settings as zs
cut = %(cut)d
pairs = %(pairs)r
CUTLOOP_RAN = cut
sel = zs.load()
print('CUTLOOP start cut=%%d foreground=%%r worker=%%r source=%%s' %% (cut, sel['foreground'], sel['worker'], sel['source']))
b.fill(0, 0, b.WIDTH, b.HEIGHT, 0)
b.text(4, 20, 'CUT %%d' %% cut, 2, 0xFFFF)
b.text(4, 60, 'PULL USB NOW', 2, 0xFFE0)
b.present()
n = 0
while True:
    p = pairs[n %% len(pairs)]
    t0 = time.ticks_us()
    zs.save(p[0], p[1])
    us = time.ticks_diff(time.ticks_us(), t0)
    print('CUTLOOP saved cut=%%d n=%%d pair=%%d us=%%d' %% (cut, n, n %% len(pairs), us))
    time.sleep_ms(n %% 7)
    n = n + 1
"""

_CHECK = """\
import os
import zeniba_settings as zs
import zeniba_storage
sel = zs.load()
print('CUTCHECK selection foreground=%r worker=%r source=%s reason=%r' % (sel['foreground'], sel['worker'], sel['source'], sel['reason']))
print('CUTCHECK private=%r' % (zeniba_storage.private_state(),))
print('CUTCHECK root=%r' % (sorted(os.listdir('/')),))
print('CUTCHECK restarted=%d' % ('CUTLOOP_RAN' not in globals()))
"""


def loop_code(cut, pairs=PAIRS):
    """MicroPython code for the raw REPL: save ``pairs`` in a loop,
    alternating, measuring each save and sleeping a varying time so a
    power cut lands at a different phase. The code never catches
    exceptions."""
    return _LOOP % {"cut": cut, "pairs": tuple(pairs)}


def check_code():
    """MicroPython code for the raw REPL: print the selection, the
    private state, the root listing and whether the interpreter is a new
    one, one CUTCHECK line each. The loop leaves a global behind, so a
    badge that kept running, on a battery, still has it."""
    return _CHECK


def parse_start(lines):
    """The last complete "CUTLOOP start" line as a dict with "cut"
    (int), "foreground" and "worker" (str or None) and "source" (str),
    or None. Lines torn by a cut never match completely."""
    out = None
    for text in lines:
        match = _START.match(text)
        if match is None:
            continue
        out = {
            "cut": int(match.group(1)),
            "foreground": ast.literal_eval(match.group(2)),
            "worker": ast.literal_eval(match.group(3)),
            "source": match.group(4),
        }
    return out


def parse_saved(lines):
    """The complete "CUTLOOP saved" lines as a list of dicts with
    "cut", "n", "pair" and "us" (ints), in order. Lines torn by a cut
    never match completely and are ignored."""
    out = []
    for text in lines:
        match = _SAVED.match(text)
        if match is None:
            continue
        out.append(
            {
                "cut": int(match.group(1)),
                "n": int(match.group(2)),
                "pair": int(match.group(3)),
                "us": int(match.group(4)),
            }
        )
    return out


def parse_check(lines):
    """The last complete set of CUTCHECK lines as a dict with
    "foreground", "worker", "source", "reason", "private" (the text as
    printed), "root" (a list) and "restarted". Raises ValueError when no
    set has all the parts."""
    last = None
    pending = None
    for text in lines:
        match = _SEL.match(text)
        if match is not None:
            pending = {
                "foreground": ast.literal_eval(match.group(1)),
                "worker": ast.literal_eval(match.group(2)),
                "source": match.group(3),
                "reason": ast.literal_eval(match.group(4)),
                "private": None,
                "root": None,
                "restarted": None,
            }
            continue
        if pending is None:
            continue
        match = _PRIVATE.match(text)
        if match is not None:
            pending["private"] = match.group(1)
        else:
            match = _ROOT.match(text)
            if match is not None:
                pending["root"] = ast.literal_eval(match.group(1))
            match = _RESTARTED.match(text)
            if match is not None:
                pending["restarted"] = match.group(1) == "1"
        if None not in (pending["private"], pending["root"], pending["restarted"]):
            last = pending
            pending = None
    if last is None:
        raise ValueError("no complete CUTCHECK lines")
    return last


def judge(saved, check, pairs=PAIRS):
    """Decide one cut. ``saved`` is :func:`parse_saved` of the console
    lines before the cut and ``check`` is :func:`parse_check` after it.
    The selection is ok when it is saved, matches a pair and is either
    the pair whose save was printed last or the next one in the cycle,
    whose save was under way or finished but whose print was lost. A badge
    that did not restart lost no power, so that cut counts as failed."""
    last_saved_pair = saved[-1]["pair"] if saved else None
    found_pair = None
    came = (check["foreground"], check["worker"])
    for index, pair in enumerate(pairs):
        if tuple(pair) == came:
            found_pair = index
            break
    result = {
        "ok": False,
        "why": "",
        "last_saved_pair": last_saved_pair,
        "found_pair": found_pair,
        "saves": len(saved),
        "in_flight": False,
    }
    if not check["restarted"]:
        result["why"] = "the badge kept running: take the battery out"
    elif not saved:
        result["why"] = "no save before the cut"
    elif check["source"] != "saved":
        result["why"] = "selection is not saved: %s %s" % (
            check["source"],
            check["reason"],
        )
    elif found_pair is None:
        result["why"] = "selection matches no saved pair"
    elif found_pair == last_saved_pair:
        result["ok"] = True
        result["why"] = "ok"
    elif found_pair == (last_saved_pair + 1) % len(pairs):
        result["ok"] = True
        result["why"] = "ok"
        result["in_flight"] = True
    else:
        result["why"] = "an older selection came back"
    return result


def summarize(results):
    """Roll a list of :func:`judge` dicts up over the cuts of a run."""
    return {
        "cuts": len(results),
        "ok": sum(1 for result in results if result["ok"]),
        "in_flight": sum(1 for result in results if result["in_flight"]),
        "saves": sum(result["saves"] for result in results),
        "failed": [i for i, result in enumerate(results) if not result["ok"]],
    }
