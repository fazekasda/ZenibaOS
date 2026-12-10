# SPDX-License-Identifier: Apache-2.0
"""Renders a session as Markdown for an evidence pull request.

`render(session)` is a pure function of `session.info` and
`session.steps()`: it reads nothing else and writes nothing. The output is
a Markdown document with a session summary table, one table per phase
(latest record of each step only), the per-step check and data details,
and a list of attachments.
"""

import json

_VERDICT_LABELS = {
    "pass": "PASS",
    "fail": "FAIL",
    "skip": "SKIP",
    "info": "INFO",
}


def _cell(text):
    """Escape a value for a Markdown table cell."""
    text = "" if text is None else str(text)
    return text.replace("|", "\\|").replace("\r\n", "<br>").replace("\n", "<br>")


def _board_line(info):
    board = info.get("board") or {}
    if not board:
        return "not identified"
    return ", ".join(f"{key}={value}" for key, value in board.items())


def _images_line(info):
    images = info.get("images") or {}
    return "<br>".join(f"{name} {image['sha256']}" for name, image in images.items())


def _commit_line(info):
    commit = info.get("repo_commit", "")
    if info.get("repo_dirty"):
        return f"{commit} (dirty tree)"
    return commit


def _phase_details(out, phase, latest):
    """Append the check bullets and data blocks for one phase."""
    phase_steps = [step_id for step_id, rec in latest.items()
                   if rec["phase"] == phase]
    wrote = False
    for step_id in phase_steps:
        rec = latest[step_id]
        checks = rec.get("checks") or []
        if checks:
            items = []
            for check in checks:
                status = "ok" if check.get("ok") else "MISS"
                items.append(f"`{status} {check.get('name', '')}: "
                             f"{check.get('detail', '')}`")
            out.append(f"- `{_cell(step_id)}` checks: " + "; ".join(items))
            wrote = True
    if wrote:
        out.append("")
    for step_id in phase_steps:
        rec = latest[step_id]
        if rec.get("data"):
            out.append(f"`{_cell(step_id)}` data:")
            out.append("```json")
            out.append(json.dumps(rec["data"], indent=2, sort_keys=True))
            out.append("```")
            out.append("")
            wrote = True
    return wrote


def render(session):
    info = session.info
    steps = session.steps()
    latest = {}
    for rec in steps:
        latest[rec["step"]] = rec

    out = []
    out.append(f"# Hardware bench session {session.path.name}")
    out.append("")
    out.append("| Item | Value |")
    out.append("| --- | --- |")
    out.append(f"| Created | {_cell(info.get('created', ''))} |")
    out.append(f"| Repository commit | {_cell(_commit_line(info))} |")
    out.append(f"| Board | {_cell(_board_line(info))} |")
    out.append(f"| Images | {_cell(_images_line(info))} |")
    out.append("")

    counts = {"pass": 0, "fail": 0, "skip": 0, "info": 0}
    for rec in latest.values():
        counts[rec["verdict"]] = counts.get(rec["verdict"], 0) + 1
    out.append("## Summary")
    out.append("")
    out.append(f"{len(latest)} steps recorded: {counts['pass']} passed, "
               f"{counts['fail']} failed, {counts['skip']} skipped, "
               f"{counts['info']} informational.")
    out.append("")

    phases = []
    for rec in steps:
        if rec["phase"] not in phases:
            phases.append(rec["phase"])
    for phase in phases:
        out.append(f"## {_cell(phase)}")
        out.append("")
        out.append("| Step | Title | Verdict | Observed | Gates |")
        out.append("| --- | --- | --- | --- | --- |")
        for step_id, rec in latest.items():
            if rec["phase"] != phase:
                continue
            gates = ", ".join(rec.get("gates") or ())
            out.append(f"| {_cell(rec['step'])} | {_cell(rec['title'])} | "
                       f"{_VERDICT_LABELS.get(rec['verdict'], rec['verdict'])} | "
                       f"{_cell(rec['observed'])} | {_cell(gates)} |")
        out.append("")
        _phase_details(out, phase, latest)

    out.append("## Attachments")
    out.append("")
    attachments = []
    for step_id, rec in latest.items():
        for att in rec.get("attachments") or ():
            attachments.append((att, step_id))
    if not attachments:
        out.append("(none)")
    else:
        for att, step_id in attachments:
            out.append(f"- `{att['name']}` ({att['sha256']}, {att['bytes']} bytes) "
                       f"- {_cell(step_id)}")
    out.append("")
    return "\n".join(out)