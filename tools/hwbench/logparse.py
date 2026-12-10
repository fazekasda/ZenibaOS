# SPDX-License-Identifier: Apache-2.0
"""Pure parsers for the console log lines the ZenibaOS images print.

The bench captures the badge's serial console as JSON Lines (see
README.md, "Serial log format"). The functions here turn that log into
structured data for the reports: output lines, key=value stats, and the
output of the P08 lifecycle gate and the S02 storage bench.

Python 3 standard library only. No I/O except :func:`read_log`.
"""

import json
import re
from typing import Dict, List, NamedTuple, Optional, Sequence, Tuple, Union

__all__ = [
    "Line",
    "read_log",
    "lines",
    "since_mark",
    "kv",
    "zeniba",
    "find",
    "find_all",
    "p08",
    "s02",
    "procman_home",
    "rtc_state",
]


class Line(NamedTuple):
    """One console output line: its text and the clock stamps of its first rx record."""

    text: str
    t: float
    m: float


def read_log(path: str, offset: int = 0) -> List[dict]:
    """Read JSON Lines records from ``path`` starting at byte ``offset``.

    A final line without a trailing newline is a record still being
    written and is ignored, as are blank lines.
    """
    records: List[dict] = []
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    segments = data.split(b"\n")
    if not data.endswith(b"\n"):
        # The final segment has no terminating newline: a record still
        # being written, so it is ignored.
        segments.pop()
    for raw in segments:
        if not raw.strip():
            continue
        try:
            record = json.loads(raw.decode("utf-8", errors="backslashreplace"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def lines(records: Sequence[dict]) -> List[Line]:
    """Rebuild the badge's output lines from the rx records.

    Consecutive rx records where the earlier one has ``p: true`` are
    joined into one line; the line carries the t and m of its first
    record. A trailing partial line is returned as-is. A partial line
    that ends with the REPL prompt ">>> " ends there, and an ev record
    for the port closing or opening ends any partial line before it;
    other tx and ev records do not break joining.
    """
    out: List[Line] = []
    pending: Optional[Line] = None
    for record in records:
        if record.get("d") == "ev" and record.get("s", "").startswith(("open", "close")):
            # The port closed or reopened: the badge reset, so a partial
            # line before it never continues after it.
            if pending is not None:
                out.append(pending)
                pending = None
            continue
        if record.get("d") != "rx":
            continue
        text = record.get("s", "")
        if pending is None:
            pending = Line(text, record.get("t", 0.0), record.get("m", 0.0))
        else:
            pending = pending._replace(text=pending.text + text)
        # A REPL prompt ends a line: whatever follows it is new output.
        if not record.get("p", False) or pending.text.endswith(PROMPT):
            out.append(pending)
            pending = None
    if pending is not None:
        out.append(pending)
    return out


def since_mark(records: Sequence[dict], label: str) -> List[dict]:
    """Return the records after the last ``mark <label>`` ev record.

    With no such mark, return all records.
    """
    wanted = "mark " + label
    last = None
    for index, record in enumerate(records):
        if record.get("d") == "ev" and record.get("s") == wanted:
            last = index
    if last is None:
        return list(records)
    return list(records[last + 1 :])


def kv(text: str) -> Dict[str, Union[int, str]]:
    """Parse whitespace-separated ``key=value`` tokens.

    Values made only of an optional "-" and digits become int;
    everything else stays str. Tokens without "=" are ignored.
    """
    out: Dict[str, Union[int, str]] = {}
    for token in text.split():
        key, sep, value = token.partition("=")
        if not sep:
            continue
        if re.fullmatch(r"-?\d+", value):
            out[key] = int(value)
        else:
            out[key] = value
    return out


def _texts(items: Sequence[Union[Line, str]]) -> List[str]:
    """Accept Line objects or plain strings, return their texts."""
    return [getattr(item, "text", item) for item in items]


def zeniba(items: Sequence[Union[Line, str]]) -> List[str]:
    """Firmware shell log lines: "ZenibaOS: " prefix removed, in order."""
    prefix = "ZenibaOS: "
    return [
        text[len(prefix) :] for text in _texts(items) if text.startswith(prefix)
    ]


def find(items: Sequence[Union[Line, str]], pattern: str) -> Optional[str]:
    """The first line matching ``pattern`` with ``re.search``, or None."""
    for text in _texts(items):
        if re.search(pattern, text):
            return text
    return None


def find_all(items: Sequence[Union[Line, str]], pattern: str) -> List[str]:
    """All lines matching ``pattern`` with ``re.search``, in order."""
    return [text for text in _texts(items) if re.search(pattern, text)]


PROMPT = ">>> "

_P08 = re.compile(r"^P08\s+(\d+) ms (.*)$")
_HOME = re.compile(
    r"procman: Home gen=(\d+) queued=(\d+) free=(\d+) alloc=(\d+)"
)
_RTC = re.compile(r"RTC_STATE ")


def p08(items: Sequence[Union[Line, str]]) -> Dict[str, object]:
    """Parse the P08 lifecycle gate's lines.

    Each line has the form ``P08 %7d ms %s``; "P08 TL " lines are
    timeline events and are skipped.
    """
    result: Dict[str, object] = {
        "begin": None,
        "end": None,
        "radio_service": None,
        "radio_dispatch": None,
        "mem_sram": None,
        "mem_psram": None,
        "limits": [],
        "checks": [],
        "result": None,
        "passed": False,
    }
    checks: List[Tuple[str, str]] = []
    limits: List[str] = []
    begin = end = None
    radio_service = radio_dispatch = mem_sram = mem_psram = None
    result_text: Optional[str] = None
    for text in _texts(items):
        match = _P08.match(text)
        if match is None:
            continue
        rest = match.group(2)
        if rest.startswith("TL ") or rest == "TL":
            continue
        head, _, tail = rest.partition(" ")
        if head == "BEGIN":
            begin = kv(tail)
        elif head == "END":
            end = kv(tail)
        elif head == "RADIO" and tail.startswith("service "):
            radio_service = kv(tail)
        elif head == "RADIO" and tail.startswith("dispatch "):
            radio_dispatch = kv(tail)
        elif head == "MEM" and tail.startswith("sram "):
            mem_sram = kv(tail)
        elif head == "MEM" and tail.startswith("psram "):
            mem_psram = kv(tail)
        elif head == "LIMIT":
            limits.append(rest[len("LIMIT ") :])
        elif head == "CHECK":
            parts = rest.split(None, 3)
            # CHECK <VERDICT> <name> ...
            if len(parts) >= 3:
                checks.append((parts[1], parts[2]))
        elif head == "RESULT":
            result_text = tail
    result["begin"] = begin
    result["end"] = end
    result["radio_service"] = radio_service
    result["radio_dispatch"] = radio_dispatch
    result["mem_sram"] = mem_sram
    result["mem_psram"] = mem_psram
    result["limits"] = limits
    result["checks"] = checks
    result["result"] = result_text
    passed = (
        result_text is not None
        and result_text.startswith("PASS")
        and all(verdict == "PASS" for verdict, _ in checks)
        and begin is not None
        and end is not None
        and begin.get("run") == end.get("run")
    )
    result["passed"] = passed
    return result


def s02(items: Sequence[Union[Line, str]]) -> Dict[str, object]:
    """Parse the S02 storage bench lines that start with "S02 ".

    Returns ``windows`` (kv dicts of WINDOW lines), ``result`` (kv of
    the RESULT line plus ``verdict``) and ``stall_max_us``.
    """
    windows: List[Dict[str, Union[int, str]]] = []
    result: Optional[Dict[str, Union[int, str]]] = None
    stall_max_us: Optional[int] = None
    for text in _texts(items):
        if not text.startswith("S02 "):
            continue
        rest = text[len("S02 ") :]
        if rest.startswith("WINDOW "):
            windows.append(kv(rest))
        elif rest.startswith("RESULT"):
            body = rest[len("RESULT ") :]
            parsed = kv(body)
            head = rest.split(None, 1)
            if len(head) >= 2:
                parsed["verdict"] = head[1].split()[0]
            result = parsed
            if isinstance(parsed.get("stall_max_us"), int):
                stall_max_us = parsed["stall_max_us"]
    return {"windows": windows, "result": result, "stall_max_us": stall_max_us}


def procman_home(items: Sequence[Union[Line, str]]) -> List[Dict[str, int]]:
    """From shell lines matching ``procman: Home gen=...``, return int dicts."""
    out: List[Dict[str, int]] = []
    for text in _texts(items):
        match = _HOME.search(text)
        if match is None:
            continue
        gen, queued, free, alloc = (int(value) for value in match.groups())
        out.append(
            {"gen": gen, "queued": queued, "free": free, "alloc": alloc}
        )
    return out


def rtc_state(text: str) -> Optional[dict]:
    """For a line containing ``RTC_STATE {json...}``, return the parsed JSON.

    Returns None when the line has no RTC_STATE or the JSON is invalid.
    """
    match = _RTC.search(text)
    if match is None:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(text, match.end())
    except (json.JSONDecodeError, ValueError):
        return None
    if isinstance(value, dict):
        return value
    return None