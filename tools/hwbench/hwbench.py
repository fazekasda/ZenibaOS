# SPDX-License-Identifier: Apache-2.0
"""The hwbench command line: runs the phases of docs/v1-hardware-validation.md.

    hwbench.py init                      create the session ($HWBENCH_SESSION)
    hwbench.py mux start|stop|status     the serial multiplexer for this session
    hwbench.py list [PHASE]              the steps of a phase, or every phase
    hwbench.py run PHASE [--from ID] [--only ID]
                                         run steps until a manual one or the end
    hwbench.py done ID --pass|--fail [--note TEXT] [--value K=V ...] [--attach FILE ...]
                                         record the operator's result for the
                                         pending manual step, then continue
    hwbench.py skip ID --note TEXT       record a step as skipped
    hwbench.py record ID --verdict V --note TEXT [--value K=V ...] [--attach FILE ...]
                                         record a step run by hand
    hwbench.py status                    the session, the pending step, the mux
    hwbench.py report                    the session as Markdown on stdout
    hwbench.py photo NAME                attach a webcam frame (HWBENCH_CAMERA)

`run` exits 0 when the phase is complete, 3 when it stopped at a manual step
(the instruction is printed and the step is pending), and 1 when a step
failed. `done` and `skip` continue the phase after recording, exactly as
`run` would.
"""

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import evidence  # noqa: E402
import phases  # noqa: E402

EXIT_DONE = 0
EXIT_FAIL = 1
EXIT_MANUAL = 3
# `run --emulated` waits this many times longer than for a badge.
EMULATED_WAIT = 4


class Ctx:
    """What a step's action gets: the session, the badge, the paths."""

    def __init__(self, session, repo, out=print):
        self.session = session
        self.repo = repo
        self.out = out
        self._badge = None
        bench = os.environ.get("BENCH")
        self.bench = Path(bench) if bench else None
        # Set by a step's action: the checks read only what follows.
        self.check_from = None
        # False while `done --fail` runs a step's `after`: no long waits.
        self.operator_passed = True
        # True only with `run --emulated`.
        self.emulated = False

    def limit(self, seconds):
        """How long to wait at most for something that a badge does within
        `seconds`. The emulator can be much slower, so it gets longer. Every
        other run keeps the badge's limit."""
        return seconds * EMULATED_WAIT if self.emulated else seconds

    @property
    def path(self):
        return self.session.path

    def badge(self):
        """The repl client for this session's mux. Raises if the mux is not running."""
        if self._badge is None:
            import repl

            self._badge = repl.Badge(str(self.path / "mux.sock"), str(self.path / "serial.jsonl"))
        return self._badge

    def mux_running(self):
        return mux_alive(self.path)

    def need_bench(self):
        if self.bench is None:
            raise phases.StepError("set BENCH to the private bench directory (mode 700)")
        st = self.bench.stat()
        if st.st_mode & 0o077:
            raise phases.StepError("BENCH %s must be mode 700" % self.bench)
        return self.bench

    def run(self, argv, check=True, capture=True, timeout=None, input=None, cwd=None):
        """Runs a host command from the repository root and returns its stdout."""
        self.out("$ " + self.session.mask(" ".join(shlex.quote(str(a)) for a in argv)))
        p = subprocess.run(
            [str(a) for a in argv],
            cwd=str(cwd or self.repo),
            capture_output=capture,
            text=True,
            timeout=timeout,
            input=input,
        )
        if check and p.returncode != 0:
            tail = (p.stderr or p.stdout or "").strip().splitlines()[-15:]
            raise phases.StepError(self.session.mask("%s exited %d:\n%s" % (argv[0], p.returncode, "\n".join(tail))))
        return p.stdout if capture else ""


# The mux ----------------------------------------------------------------


def mux_pid(path):
    try:
        return int((path / "mux.pid").read_text().strip())
    except (OSError, ValueError):
        return None


def mux_alive(path):
    pid = mux_pid(path)
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return (path / "mux.sock").exists()


def mux_start(session, device):
    path = session.path
    if mux_alive(path):
        print("mux already running, pid %d" % mux_pid(path))
        return 0
    out = open(path / "mux.out", "ab")
    p = subprocess.Popen(
        [
            sys.executable,
            str(HERE / "serialmux.py"),
            "--device",
            device,
            "--log",
            str(path / "serial.jsonl"),
            "--sock",
            str(path / "mux.sock"),
        ],
        stdout=out,
        stderr=out,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    out.close()
    (path / "mux.pid").write_text("%d\n" % p.pid)
    for _ in range(50):
        if (path / "mux.sock").exists():
            break
        time.sleep(0.1)
    session.update_info(mux_device=device)
    print("mux started, pid %d, device %s" % (p.pid, device))
    return 0


def mux_stop(session):
    import serialmux

    path = session.path
    if not mux_alive(path):
        print("mux not running")
        return 0
    try:
        serialmux.request(str(path / "mux.sock"), {"op": "stop"})
    except OSError:
        pid = mux_pid(path)
        if pid:
            os.kill(pid, signal.SIGTERM)
    # The stop reply precedes socket cleanup. Wait until a subsequent
    # status or flash command will no longer see the old mux as live.
    deadline = time.monotonic() + 5.0
    while mux_alive(path):
        if time.monotonic() >= deadline:
            print("mux did not stop within 5 seconds", file=sys.stderr)
            return 1
        time.sleep(0.02)
    print("mux stopped")
    return 0


# Running steps --------------------------------------------------------


def _mark(ctx, step):
    if not ctx.mux_running():
        return None
    try:
        return ctx.badge().mark("step %s" % step.id)
    except OSError:
        return None


def _checks(ctx, step, offset, deadline):
    """Waits until every console check of the step matches after `offset`
    or the deadline passes. Returns the list of check results."""
    if not step.expect:
        return []
    if offset is None:
        return [{"name": name, "ok": False, "detail": "no serial log: the mux is not running"}
                for name, _ in step.expect]
    badge = ctx.badge()
    settled = None
    while True:
        found = badge.find_since(offset, [pattern for _, pattern in step.expect])
        failed = [hit for hit in badge.find_since(offset, list(step.fail_on)) if hit] if step.fail_on else []
        now = time.monotonic()
        if all(found) and settled is None:
            # A line in fail_on can follow the expected ones: "launched" is
            # printed before the app's start() has returned.
            settled = now + step.settle
        if failed or now >= (deadline if settled is None else settled):
            out = [
                {"name": name, "ok": bool(hit), "detail": hit or "not seen: /%s/" % pattern}
                for (name, pattern), hit in zip(step.expect, found)
            ]
            out += [{"name": "failure line", "ok": False, "detail": hit} for hit in failed]
            if step.in_order and all(found):
                at = [badge.first_index(offset, pattern) for _, pattern in step.expect]
                out.append({"name": "in this order", "ok": at == sorted(at), "detail": "lines %r" % (at,)})
            return out
        time.sleep(0.2)


def _record(ctx, step, verdict, *, observed="", checks=(), data=None, attachments=(), started=None, note=""):
    attachments = list(attachments)
    if step.photo:
        shot = phases.snapshot(ctx, step.id.replace(".", "-"))
        if shot:
            attachments.append(shot)
    rec = ctx.session.record(
        step.id,
        phase=step.phase,
        title=step.title,
        kind=step.kind,
        verdict=verdict,
        expected=step.screen or step.instruction,
        observed=observed or note,
        checks=list(checks),
        data=data or {},
        attachments=list(attachments),
        started=started,
        finished=time.time(),
        gates=list(step.gates),
    )
    mark = {"pass": "PASS", "fail": "FAIL", "skip": "SKIP", "info": "INFO"}[verdict]
    print("%s %s %s" % (mark, step.id, step.title))
    for c in checks:
        print("    %s %s: %s" % ("ok  " if c["ok"] else "MISS", c["name"], c["detail"]))
    return rec


def _prompt(step, need):
    """Prints a manual step's instruction as a block the operator (or the
    agent driving the bench) can act on."""
    print()
    print("=" * 72)
    print("MANUAL %s  %s" % (step.id, step.title))
    print("-" * 72)
    print(need.get("instruction") or step.instruction)
    screen = need.get("screen") or step.screen
    if screen:
        print()
        print("Expected screen: " + screen)
    if step.asks:
        print()
        print("Record with --value: " + ", ".join(step.asks))
    print("-" * 72)
    print("When done: hwbench.py done %s --pass|--fail [--note TEXT]" % step.id)
    print("=" * 72)


def run_steps(ctx, phase, start=None, only=None):
    steps = phases.phase_steps(phase)
    ids = [s.id for s in steps]
    state = ctx.session.get_state()
    if state.get("pending"):
        print("step %s is waiting for the operator; finish it with `done` or `skip`" % state["pending"]["id"])
        return EXIT_MANUAL
    i = 0
    if only:
        steps = [s for s in steps if s.id == only]
        if not steps:
            raise SystemExit("no step %s in %s" % (only, phase))
    elif start:
        if start not in ids:
            raise SystemExit("no step %s in %s" % (start, phase))
        i = ids.index(start)
    elif state.get("phase") == phase and state.get("next") in ids:
        i = ids.index(state["next"])
    for step in steps[i:]:
        rc = run_one(ctx, step)
        if rc != EXIT_DONE:
            return rc
        if only:
            return EXIT_DONE
    ctx.session.set_state({"phase": phase, "next": None})
    print("phase %s complete" % phase)
    return EXIT_DONE


def run_one(ctx, step, resumed=None):
    started = time.time()
    offset = resumed["offset"] if resumed else _mark(ctx, step)
    data = dict(resumed.get("data", {})) if resumed else {}
    if ctx.emulated:
        data["emulated"] = True
    files = list(resumed.get("attachments", ())) if resumed else []
    ctx.session.set_state({"phase": step.phase, "next": step.id})
    ctx.check_from = None
    try:
        if step.action is not None:
            got = step.action(ctx)
            if got:
                data.update(got)
    except phases.NeedOperator as need:
        ctx.session.set_state({
            "phase": step.phase,
            "next": step.id,
            "pending": {"id": step.id, "offset": offset, "started": started, "data": data, "attachments": files,
                        "resume": True, "instruction": need.instruction, "screen": need.screen},
        })
        _prompt(step, {"instruction": need.instruction, "screen": need.screen})
        return EXIT_MANUAL
    except phases.StepError as e:
        data.update(e.data)
        _record(ctx, step, "fail", observed=ctx.session.mask(str(e)), data=data, started=started, attachments=files,
                checks=_checks(ctx, step, offset, time.monotonic()))
        return EXIT_FAIL
    except Exception as e:  # noqa: BLE001 - a bench bug must still leave a record
        import traceback

        tb = ctx.session.mask(traceback.format_exc()).strip().splitlines()
        _record(ctx, step, "fail", observed=ctx.session.mask("%s: %s" % (type(e).__name__, e)),
                data=dict(data, traceback=tb[-6:]), started=started, attachments=files)
        return EXIT_FAIL
    if step.needs_operator and not resumed:
        ctx.session.set_state({
            "phase": step.phase,
            "next": step.id,
            "pending": {"id": step.id, "offset": offset, "started": started, "data": data, "resume": False},
        })
        _prompt(step, {})
        return EXIT_MANUAL
    checks = _checks(ctx, step, ctx.check_from or offset, time.monotonic() + ctx.limit(step.timeout))
    ok = all(c["ok"] for c in checks)
    verdict = "pass" if ok else "fail"
    _record(ctx, step, verdict, checks=checks, data=data, started=started, attachments=files,
            observed=data.pop("observed", "") if "observed" in data else "")
    if not ok:
        return EXIT_FAIL
    _advance(ctx, step)
    return EXIT_DONE


def _advance(ctx, step):
    steps = phases.phase_steps(step.phase)
    ids = [s.id for s in steps]
    k = ids.index(step.id)
    nxt = ids[k + 1] if k + 1 < len(ids) else None
    ctx.session.set_state({"phase": step.phase, "next": nxt})


def _need_asks(step, data):
    """A step that asks for values cannot pass without them."""
    missing = [k for k in step.asks if data.get(k) is None or not str(data[k]).strip()]
    if missing:
        raise SystemExit("step %s needs --value for: %s" % (step.id, ", ".join(missing)))


def finish_manual(ctx, step_id, passed, note, values, attach, skip=False):
    state = ctx.session.get_state()
    pending = state.get("pending")
    step = phases.find_step(step_id)
    if pending is not None and pending["id"] != step_id:
        raise SystemExit("step %s is pending; finish it first" % pending["id"])
    if pending is None:
        if not skip:
            raise SystemExit("step %s is not waiting for the operator" % step_id)
        pending = {"id": step_id, "offset": None, "started": time.time(), "data": {}, "resume": False}
    data = dict(pending.get("data", {}))
    data.update(values)
    if passed and not pending.get("resume"):
        _need_asks(step, data)
    files = list(pending.get("attachments", ())) + [ctx.session.attach(a) for a in attach]
    if skip:
        _record(ctx, step, "skip", note=note, data=data, attachments=files, started=pending["started"])
        ctx.session.set_state({"phase": step.phase, "next": step.id})
        _advance(ctx, step)
        return EXIT_DONE
    if pending.get("resume"):
        # An auto step that needed the operator: run its action again now.
        ctx.session.set_state({"phase": step.phase, "next": step.id})
        if not passed:
            _record(ctx, step, "fail", observed=note, data=data, attachments=files, started=pending["started"],
                    checks=[{"name": "operator", "ok": False, "detail": note or "not as expected"}])
            return EXIT_FAIL
        if note:
            data["operator"] = note
        return run_one(ctx, step, resumed={"offset": pending["offset"], "data": data, "attachments": files})
    checks = []
    ctx.operator_passed = bool(passed)
    try:
        if step.after is not None:
            got = step.after(ctx)
            if got:
                data.update(got)
    except Exception as e:  # noqa: BLE001 - the operator's work must leave a record
        what = str(e) if isinstance(e, phases.StepError) else "%s: %s" % (type(e).__name__, e)
        checks.append({"name": "host check", "ok": False, "detail": ctx.session.mask(what)})
    checks += _checks(ctx, step, pending["offset"], time.monotonic() + (step.timeout if passed else 0))
    checks.insert(0, {"name": "operator", "ok": bool(passed), "detail": note or ("as expected" if passed else "not as expected")})
    ok = all(c["ok"] for c in checks)
    _record(ctx, step, "pass" if ok else "fail", observed=note, checks=checks, data=data,
            attachments=files, started=pending["started"])
    ctx.session.set_state({"phase": step.phase, "next": step.id})
    if not ok:
        return EXIT_FAIL
    _advance(ctx, step)
    return EXIT_DONE


# Commands -------------------------------------------------------------


def _git(*args):
    """Output of a git command in this checkout, or "" without git."""
    try:
        p = subprocess.run(["git", *args], cwd=str(HERE), capture_output=True, text=True)
    except OSError:
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def repo_root():
    top = _git("rev-parse", "--show-toplevel")
    return Path(top) if top else HERE.parent.parent


def session_path():
    p = os.environ.get("HWBENCH_SESSION")
    if not p:
        raise SystemExit("set HWBENCH_SESSION to the session directory")
    return Path(p)


def open_session(recording=False):
    """Opens the session with the secrets it must never store. Commands
    that run or record steps refuse to start without BENCH, because the
    list of secrets is there."""
    s = evidence.Session.open(session_path())
    bench = os.environ.get("BENCH")
    if not bench:
        if recording:
            raise SystemExit("set BENCH to the private bench directory: it lists the secrets to keep out")
        return s
    redact = Path(bench) / "redact.txt"
    if redact.exists():
        s.set_redactions([v for v in redact.read_text().splitlines() if v.strip()])
    elif recording and ((Path(bench) / "hotspot.json").exists() or s.steps()):
        raise SystemExit("%s is missing: it lists the secrets to keep out of the session" % redact)
    return s


def cmd_init(args):
    commit = _git("rev-parse", "HEAD") or "unknown"
    dirty = bool(_git("status", "--porcelain"))
    info = {
        "plan": "docs/v1-hardware-validation.md",
        "repo_commit": commit,
        "repo_dirty": dirty,
        "host": os.uname().nodename,
        "operator_note": args.note or "",
        "board": {"usb_serial": args.serial} if args.serial else {},
        "images": {},
    }
    s = evidence.Session.create(session_path(), info=info)
    print("session %s created at commit %s%s" % (s.path, commit[:12], " (dirty tree)" if dirty else ""))
    return 0


def cmd_mux(args):
    s = open_session()
    if args.action == "start":
        serial = s.info.get("board", {}).get("usb_serial")
        if not args.device and serial:
            import devices

            device = devices.serial_glob(serial)
        else:
            device = args.device or s.info.get("mux_device") or phases.only_serial_port()
        return mux_start(s, device)
    if args.action == "stop":
        return mux_stop(s)
    if not mux_alive(s.path):
        print("mux not running")
        return 1
    import serialmux

    print(json.dumps(serialmux.request(str(s.path / "mux.sock"), {"op": "status"}), indent=2))
    return 0


def cmd_list(args):
    for name in ([args.phase] if args.phase else phases.PHASES):
        print("%s  %s" % (name, phases.PHASE_TITLES.get(name, "")))
        for st in phases.phase_steps(name):
            print("  %-7s %-7s %s%s" % (st.id, st.kind, st.title, ("  [" + ", ".join(st.gates) + "]") if st.gates else ""))
    return 0


def cmd_run(args):
    ctx = Ctx(open_session(recording=True), repo_root())
    if args.emulated:
        # The emulator's port is a pseudo-terminal, a badge's never is.
        device = os.path.realpath(ctx.session.info.get("mux_device") or "")
        if not device.startswith("/dev/pts/"):
            raise SystemExit("--emulated is only for the emulator's port, and the mux has another device")
        ctx.emulated = True
    return run_steps(ctx, args.phase, start=args.start, only=args.only)


def _values(pairs):
    out = {}
    for p in pairs or ():
        k, sep, v = p.partition("=")
        if not sep:
            raise SystemExit("--value takes KEY=VALUE, got %r" % p)
        out[k] = v
    return out


def _continue(ctx, step_id, rc):
    if rc != EXIT_DONE:
        return rc
    phase = phases.find_step(step_id).phase
    state = ctx.session.get_state()
    if state.get("next") is None:
        print("phase %s complete" % phase)
        return EXIT_DONE
    return run_steps(ctx, phase)


def cmd_done(args):
    ctx = Ctx(open_session(recording=True), repo_root())
    rc = finish_manual(ctx, args.id, args.passed, args.note or "", _values(args.value), args.attach or [])
    return rc if args.no_continue else _continue(ctx, args.id, rc)


def cmd_skip(args):
    ctx = Ctx(open_session(recording=True), repo_root())
    rc = finish_manual(ctx, args.id, False, args.note, {}, [], skip=True)
    return rc if args.no_continue else _continue(ctx, args.id, rc)


def cmd_record(args):
    """Records a step the operator or the agent ran by hand, with its
    evidence, and moves the phase on past it."""
    ctx = Ctx(open_session(recording=True), repo_root())
    step = phases.find_step(args.id)
    state = ctx.session.get_state()
    if state.get("pending") and state["pending"]["id"] != args.id:
        raise SystemExit("step %s is pending; finish it first" % state["pending"]["id"])
    values = _values(args.value)
    if args.verdict in ("pass", "info"):
        _need_asks(step, values)
    files = [ctx.session.attach(a) for a in args.attach or []]
    _record(ctx, step, args.verdict, note=args.note, data=values, attachments=files,
            started=time.time())
    ctx.session.set_state({"phase": step.phase, "next": step.id})
    if args.verdict in ("pass", "skip", "info"):
        _advance(ctx, step)
    return EXIT_DONE if args.verdict != "fail" else EXIT_FAIL


def cmd_status(args):
    s = open_session()
    print("session  %s" % s.path)
    print("commit   %s" % s.info.get("repo_commit"))
    print("state    %s" % json.dumps(s.get_state()))
    print("mux      %s" % ("running" if mux_alive(s.path) else "stopped"))
    last = {}
    for r in s.steps():
        last[r["step"]] = r["verdict"]
    print("steps    %d recorded: %s" % (len(last), ", ".join("%s=%s" % kv for kv in sorted(last.items()))))
    return 0


def cmd_photo(args):
    ctx = Ctx(open_session(), repo_root())
    shot = phases.snapshot(ctx, args.name)
    if shot is None:
        print("no camera at %s" % phases.CAMERA)
        return 1
    print(ctx.path / "attachments" / shot["name"])
    return 0


def cmd_report(args):
    import report

    s = open_session(recording=True)
    leaks = s.leaks()
    if leaks:
        print("hwbench: a secret is in these session files: %s" % ", ".join(leaks), file=sys.stderr)
        return EXIT_FAIL
    sys.stdout.write(report.render(s))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="hwbench", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("--note")
    p.add_argument("--serial", help="the badge's USB serial number, when H1.02 will not run in this session")
    p.set_defaults(fn=cmd_init)
    p = sub.add_parser("mux")
    p.add_argument("action", choices=("start", "stop", "status"))
    p.add_argument("--device", help="serial device path or glob (default: the session's, else the only Raspberry Pi or "
                                       "Pimoroni port)")
    p.set_defaults(fn=cmd_mux)
    p = sub.add_parser("list")
    p.add_argument("phase", nargs="?")
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser("run")
    p.add_argument("phase")
    p.add_argument("--from", dest="start")
    p.add_argument("--only")
    p.add_argument("--emulated", action="store_true",
                   help="the port is the emulator's: wait %d times longer than for a badge" % EMULATED_WAIT)
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("done")
    p.add_argument("id")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--pass", dest="passed", action="store_true")
    g.add_argument("--fail", dest="passed", action="store_false")
    p.add_argument("--note")
    p.add_argument("--value", action="append")
    p.add_argument("--attach", action="append")
    p.add_argument("--no-continue", action="store_true")
    p.set_defaults(fn=cmd_done)
    p = sub.add_parser("skip")
    p.add_argument("id")
    p.add_argument("--note", required=True)
    p.add_argument("--no-continue", action="store_true")
    p.set_defaults(fn=cmd_skip)
    p = sub.add_parser("record", help="record a step run by hand, with its evidence")
    p.add_argument("id")
    p.add_argument("--verdict", required=True, choices=("pass", "fail", "skip", "info"))
    p.add_argument("--note", required=True)
    p.add_argument("--value", action="append")
    p.add_argument("--attach", action="append")
    p.set_defaults(fn=cmd_record)
    p = sub.add_parser("status")
    p.set_defaults(fn=cmd_status)
    p = sub.add_parser("report")
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser("photo", help="attach one webcam frame to the session")
    p.add_argument("name")
    p.set_defaults(fn=cmd_photo)
    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except evidence.SessionError as e:
        print("hwbench: %s" % e, file=sys.stderr)
        return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
