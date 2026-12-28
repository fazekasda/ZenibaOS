#!/usr/bin/env python3
"""Repeat the emulator checks on one commit (task E20).

  ci/sim-repeat.py plan --jobs N --sets M      check the numbers, print the job list
  ci/sim-repeat.py run --out DIR --sets M      build the images, then run M sets
  ci/sim-repeat.py total --jobs N --sets M DIR add up the results of all jobs

A set is every check whose name starts with tufty2350-sim-, once, in one
`nix build`. See "Repeat the checks" in tools/sim/README.md. `run` writes only
text: results.json and the log of each check that did not pass. `ci/results.sh
verify-text` guards that directory before it leaves a runner.

Nothing here repeats a failed check to get a pass. Every result counts.
"""

import argparse
import glob
import html
import json
import os
import platform
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PREFIX = "tufty2350-sim-"

MAX_JOBS = 20
MAX_SETS = 30
# A set takes 8 to 15 minutes on a GitHub runner. The limit only ends a hang. A
# check with a limit of its own must reach that first: the USB/IP check started
# 6.5 minutes into a set, and ends itself after 40.
SET_MINUTES = 55
# GitHub ends a job after 360 minutes. The rest is for Nix and the upload.
RUN_MINUTES = 330

# ci/results.sh refuses a directory over 2 MiB.
LOG_BUDGET = 1536 * 1024
LOG_BYTES = 128 * 1024
# GitHub refuses a step summary over 1 MiB.
SUMMARY_BYTES = 1000 * 1000
TAIL_BYTES = 3000
# A shorter excerpt says nothing. Then the summary has none.
TAIL_LEAST = 200
TAIL_LINES = 15
# Some checks print the badge's console after the reason.
REASON = re.compile(r"\bFAIL|Error\b|\berror:")
REASON_LINES = 5

# Nix's activity and result numbers (src/libutil/include/nix/util/logging.hh).
ACT_BUILD = 105
RES_BUILD_LOG_LINE = 101

PASS, FAIL, UNFINISHED, NOT_RUN = "pass", "fail", "unfinished", "not run"


def clean(text):
    """Printable text only, without terminal colours."""
    text = re.sub(r"\x1b(\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)|.)", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(c if c.isprintable() or c in "\n\t" else "?" for c in text)


def tail_bytes(text, limit):
    data = text.encode("utf-8", "replace")
    if len(data) <= limit:
        return text
    return data[-limit:].decode("utf-8", "ignore") if limit > 0 else ""


class Watch:
    """Follows `nix build --log-format internal-json`: when the builder of each
    derivation started and stopped, and what it printed."""

    def __init__(self):
        self.builds = {}  # derivation -> {"start", "stop", "lines"}
        self.errors = []
        self.active = {}

    def feed(self, line, now):
        if not line.startswith("@nix "):
            self.errors.append(clean(line.rstrip("\n")))
            return
        event = json.loads(line[5:])
        action = event.get("action")
        if action == "start" and event.get("type") == ACT_BUILD:
            build = {"start": now, "stop": None, "lines": []}
            self.builds[event["fields"][0]] = self.active[event["id"]] = build
        elif action == "stop" and event["id"] in self.active:
            self.active.pop(event["id"])["stop"] = now
        elif action == "result" and event.get("type") == RES_BUILD_LOG_LINE and event["id"] in self.active:
            self.active[event["id"]]["lines"].append(event["fields"][0])
        elif action == "msg" and event.get("level", 0) <= 1:
            self.errors.append(clean(event.get("msg", "")))


def judge(build, valid, cut_at):
    """The outcome of one repeat. A pass needs both: Nix ran the builder during
    this set, and the output exists. cut_at is when the set was stopped, or None.
    A builder that ended before that has failed, whatever ran beside it."""
    if build is None:
        return NOT_RUN, "the output existed already" if valid else "Nix never started it"
    if valid:
        return PASS, None
    if cut_at is not None and (build["stop"] is None or build["stop"] >= cut_at):
        return UNFINISHED, "still running after %d minutes, stopped by ci/sim-repeat.py" % SET_MINUTES
    return FAIL, None


def nix_eval(tags):
    with open(os.path.join(HERE, "sim-repeat.nix")) as f:
        function = f.read()
    # JSON inside a Nix string. The values hold no "${".
    arguments = json.dumps(json.dumps({"prefix": PREFIX, "tags": tags}))
    out = subprocess.run(
        ["nix", "eval", "--json", ".#checks.%s-linux" % platform.machine(), "--apply",
         "(%s) (builtins.fromJSON %s)" % (function, arguments)],
        check=True, stdout=subprocess.PIPE, text=True).stdout
    return json.loads(out)


def assert_same(checks):
    """Every repeat is its check: same builder, arguments, inputs, environment
    and system features. Only SIM_REPEAT and the output path may differ."""
    def normal(shown, d):
        def strip(value):
            if isinstance(value, dict):
                return {k: strip(v) for k, v in value.items() if k != "SIM_REPEAT"}
            return [strip(v) for v in value] if isinstance(value, list) else value
        out = os.path.basename(d["out"])
        text = json.dumps(strip(shown[os.path.basename(d["drv"])]), sort_keys=True)
        # The environment names the whole path, the outputs may leave out the store.
        return text.replace(out, "OUT").replace(out.split("-")[0], "OUT")

    drvs = [d["drv"] for c in checks.values() for d in [c["original"]] + c["repeats"]]
    shown = json.loads(subprocess.run(["nix", "derivation", "show"] + drvs, check=True,
                                      stdout=subprocess.PIPE, text=True).stdout)
    shown = {os.path.basename(k): v for k, v in shown.get("derivations", shown).items()}
    seen = set()
    for name, c in checks.items():
        for d in c["repeats"]:
            if normal(shown, d) != normal(shown, c["original"]):
                sys.exit("sim-repeat: a repeat of %s is not the same check" % name)
            seen.add(d["out"])
        seen.add(c["original"]["out"])
    if len(seen) != len(drvs):
        sys.exit("sim-repeat: two repeats share an output")


def is_valid(path):
    return subprocess.run(["nix-store", "--check-validity", path], stderr=subprocess.DEVNULL).returncode == 0


def run_set(repeats):
    """Runs one set, name -> derivation. Returns the outcome of each check."""
    already = {name for name, d in repeats.items() if is_valid(d["out"])}
    # The flags of `ci/results.sh build`, and Nix's own settings for the number
    # of builds at a time, so a set loads the runner as the job sim-native does.
    # Without substitutes, nothing but a run can make an output.
    command = ["nix", "build", "--no-link", "--keep-going", "--fallback", "--option", "substitute", "false",
               "--log-format", "internal-json"] + [d["drv"] + "^out" for d in repeats.values()]
    watch, start, cut_at = Watch(), time.monotonic(), None
    process = subprocess.Popen(command, stderr=subprocess.PIPE, text=True, errors="replace")

    def stop():
        nonlocal cut_at
        cut_at = time.monotonic()
        process.send_signal(signal.SIGINT)
        try:
            process.wait(60)
        except subprocess.TimeoutExpired:
            process.kill()

    timer = threading.Timer(SET_MINUTES * 60, stop)
    timer.start()
    for line in process.stderr:
        watch.feed(line, time.monotonic())
    process.wait()
    timer.cancel()
    end = time.monotonic()

    checks, logs = {}, {}
    for name, d in repeats.items():
        build = None if name in already else watch.builds.get(d["drv"])
        outcome, reason = judge(build, is_valid(d["out"]), cut_at)
        checks[name] = result = {"outcome": outcome}
        if build:
            result["start"] = round(build["start"] - start, 1)
            result["seconds"] = round((build["stop"] or end) - build["start"], 1)
        if outcome != PASS:
            why = [reason] if reason else [
                line for e in watch.errors if os.path.basename(d["drv"]) in e for line in e.splitlines()[:3]]
            logs[name] = clean("\n".join((build["lines"] if build else watch.errors) + why)) + "\n"
    return {"seconds": round(end - start, 1), "checks": checks}, logs


def write_results(out, results, logs):
    """Written anew after every set, so a job that GitHub stops leaves the sets
    it finished. The logs share LOG_BUDGET, and each keeps its end."""
    os.makedirs(os.path.join(out, "logs"), exist_ok=True)
    limit = min(LOG_BYTES, LOG_BUDGET // max(1, len(logs)))
    for name, text in logs.items():
        kept = tail_bytes(text, limit - 100)
        if kept != text:
            kept = "[cut to the last %d bytes]\n%s" % (limit - 100, kept)
        with open(os.path.join(out, "logs", name), "w") as f:
            f.write(kept)
    with open(os.path.join(out, "results.json.new"), "w") as f:
        json.dump(results, f, indent=1)
        f.write("\n")
    os.replace(os.path.join(out, "results.json.new"), os.path.join(out, "results.json"))


def git(*command):
    return subprocess.run(["git"] + list(command), check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def setting(name):
    return subprocess.run(["nix", "config", "show", name], stdout=subprocess.PIPE, text=True).stdout.strip()


def run(a):
    began = time.monotonic()
    if not re.fullmatch(r"[a-zA-Z0-9-]+", a.run):
        sys.exit("sim-repeat: --run may hold letters, digits and hyphens")
    if os.path.exists(a.out) and os.listdir(a.out):
        sys.exit("sim-repeat: %s is not empty" % a.out)
    results = {
        "job": a.job, "run": a.run, "commit": git("rev-parse", "HEAD"),
        "changed_files": bool(git("status", "--porcelain", "--untracked-files=no")),
        "asked": a.sets, "status": "images", "sets": [], "checks": {},
        "cpus": os.cpu_count(), "max_jobs": setting("max-jobs"), "cores": setting("cores"),
    }
    logs = {}

    def end(status):
        results["status"] = status
        write_results(a.out, results, logs)

    end("images")
    tags = ["%s-%d-%d" % (a.run, a.job, n) for n in range(1, a.sets + 1)]
    checks = nix_eval(tags)
    if a.only:
        checks = {name: c for name, c in checks.items() if re.search(a.only, name)}
    if not checks:
        end("no checks")
        sys.exit("sim-repeat: no check to repeat")
    assert_same(checks)
    results["checks"] = {name: {"limit": c["limit"]} for name, c in checks.items()}
    print("commit %s, %d sets of:" % (results["commit"], a.sets), *checks, sep="\n  ", flush=True)

    last_start = began + (a.minutes - SET_MINUTES) * 60
    # Roots, so that nothing collects the images between two sets.
    roots = tempfile.mkdtemp(prefix="sim-repeat-")
    try:
        try:
            built = subprocess.run(
                ["nix", "build", "--fallback", "--print-build-logs", "--out-link", os.path.join(roots, "inputs")]
                + [c["inputs"] + "^out" for c in checks.values()],
                timeout=max(1, last_start - time.monotonic())).returncode == 0
        except subprocess.TimeoutExpired:
            built = False
        results["images_seconds"] = round(time.monotonic() - began, 1)
        if not built:
            end("images failed")
            sys.exit("sim-repeat: the images did not build, so no check ran")
        print("images ready after %.0f s" % results["images_seconds"], flush=True)

        status = "complete"
        for n in range(1, a.sets + 1):
            if time.monotonic() > last_start:
                status = "stopped early"
                break
            end("running")
            one, failed = run_set({name: c["repeats"][n - 1] for name, c in checks.items()})
            results["sets"].append(dict(one, set=n))
            for name, text in failed.items():
                file = "set%02d-%s.log" % (n, name)
                logs[file] = text
                one["checks"][name]["log"] = "logs/" + file
            print("set %d of %d, %.0f s: %s" % (n, a.sets, one["seconds"], ", ".join(
                "%s %s %.0f s" % (name[len(PREFIX):], r["outcome"], r.get("seconds", 0))
                for name, r in one["checks"].items())), flush=True)
            for name, text in failed.items():
                print("--- %s, set %d: %s\n%s---" % (
                    name, n, one["checks"][name]["outcome"], excerpt(text, TAIL_BYTES)), flush=True)
        end(status)
    finally:
        shutil.rmtree(roots)

    bad = sum(r["outcome"] != PASS for s in results["sets"] for r in s["checks"].values())
    print("%s: %d of %d sets, %d results that are no pass" % (status, len(results["sets"]), a.sets, bad))
    return 1 if bad or len(results["sets"]) != a.sets else 0


def excerpt(text, limit):
    """The last lines of a log, after the first lines that name a failure."""
    lines = clean(text).splitlines()
    named = [line[:200] for line in lines[:-TAIL_LINES] if REASON.search(line)][:REASON_LINES]
    head = "\n".join(named + ["[...]", ""]) if named else ""
    if len(head.encode()) > limit // 2:
        head = ""
    return head + tail_bytes("\n".join(lines[-TAIL_LINES:]), limit - len(head.encode()))


def escaped(text, limit):
    """An excerpt as HTML, within the limit after escaping."""
    size = limit
    while len(html.escape(excerpt(text, size)).encode()) > limit:
        size = size * 3 // 4
    return html.escape(excerpt(text, size))


def table(rows):
    return ["| " + " | ".join(str(c) for c in row) + " |" for row in rows[:1] + [["---"] * len(rows[0])] + rows[1:]]


def add_up(directory, jobs, sets):
    """Returns the summary as Markdown, and whether every job ran every set and
    every result is a pass."""
    problems, found, where = [], {}, {}
    # download-artifact makes a directory per job, but not for a single one.
    for path in sorted(glob.glob(os.path.join(directory, "results.json"))
                       + glob.glob(os.path.join(directory, "*", "results.json"))):
        with open(path) as f:
            r = json.load(f)
        if r["job"] in found or not 1 <= r["job"] <= jobs:
            problems.append("There is a second or unexpected result of job %d." % r["job"])
            continue
        found[r["job"]], where[r["job"]] = r, os.path.dirname(path)
    for job in range(1, jobs + 1):
        if job not in found:
            problems.append("Job %d is missing: it left no result." % job)
            continue
        r = found[job]
        done, status = len(r["sets"]), r["status"]
        if status == "images failed":
            problems.append("Job %d ran no check: the images did not build." % job)
        elif done != sets:
            problems.append("Job %d ran %d of %d sets: %s." % (
                job, done, sets, {"stopped early": "it stopped starting sets to end in time",
                                  "running": "it ended during a set"}.get(status, status)))
        elif status != "complete":
            problems.append("Job %d did not end properly: %s." % (job, status))
        if r.get("changed_files"):
            problems.append("Job %d ran with changed files." % job)
    # A job may end before it knows its checks. It is reported above.
    ran = {job: r for job, r in found.items() if r["sets"] or r["status"] not in ("images", "images failed", "no checks")}
    for job, r in ran.items():
        if not r["checks"]:
            problems.append("Job %d has no list of checks." % job)
        if sorted(s["set"] for s in r["sets"]) != list(range(1, len(r["sets"]) + 1)):
            problems.append("Job %d does not have each set once." % job)
        if any(set(s["checks"]) - set(r["checks"]) for s in r["sets"]):
            problems.append("Job %d has results of checks that it does not list." % job)
    for key, what, among in (("commit", "commits", found), ("run", "runs", found), ("checks", "lists of checks", ran)):
        if len({json.dumps(r[key], sort_keys=True) for r in among.values()}) > 1:
            problems.append("The jobs had different %s." % what)

    names = sorted({name for r in found.values() for name in r["checks"]})
    if not names:
        problems.append("No check ran.")
    counts = {name: {PASS: 0, FAIL: 0, UNFINISHED: 0, NOT_RUN: 0} for name in names}
    times, limits, bad = {name: [] for name in names}, {}, []
    for job, r in found.items():
        limits.update({name: c["limit"] for name, c in r["checks"].items()})
        for s in r["sets"]:
            for name in r["checks"]:
                result = s["checks"].get(name, {"outcome": NOT_RUN})
                counts[name][result["outcome"]] += 1
                if result["outcome"] in (PASS, FAIL):
                    times[name].append(result["seconds"])
                if result["outcome"] != PASS:
                    bad.append((name, job, s["set"], result))

    for name in names:
        if sum(counts[name].values()) != jobs * sets:
            problems.append("`%s` has %d of %d results." % (name, sum(counts[name].values()), jobs * sets))

    total = sum(len(r["sets"]) for r in found.values())
    good = not problems and not bad
    lines = ["## Emulator checks, repeated", "",
             "**%s**" % ("Every repeat passed." if good else " ".join(filter(None, [
                 "Results that are not a pass: %d." % len(bad) if bad else "No check failed." if total else "",
                 "The measurement is incomplete." if problems else ""]))), "",
             "- Commit: %s" % ", ".join(sorted({"`%s`" % r["commit"] for r in found.values()}) or ["unknown"]),
             "- Sets: %d of %d (%d jobs with %d each)" % (total, jobs * sets, jobs, sets)]
    machines = sorted({"%s CPUs, max-jobs %s, cores %s" % (r["cpus"], r["max_jobs"], r["cores"])
                       for r in found.values()})
    lines += ["- Runner: " + m for m in machines]
    lines += ["- **%s**" % p for p in problems] + [""]
    if names:
        rows = [["Check", "Passed", "Failed", "Unfinished", "Not run", "Median", "Slowest", "Limit"]]
        for name in names:
            t, c = times[name], counts[name]
            rows.append(["`%s`" % name, c[PASS], c[FAIL], c[UNFINISHED], c[NOT_RUN],
                         "%.0f s" % statistics.median(t) if t else "-", "%.0f s" % max(t) if t else "-",
                         "%d s" % limits[name] if limits.get(name) else "none"])
        lines += table(rows) + [""]
    rows = [["Job", "Images", "Sets", "Slowest set", "Ended"]]
    for job in range(1, jobs + 1):
        r = found.get(job)
        rows.append([job, "%.0f s" % r["images_seconds"] if "images_seconds" in r else "-", len(r["sets"]),
                     "%.0f s" % max(s["seconds"] for s in r["sets"]) if r["sets"] else "-", r["status"]]
                    if r else [job, "-", 0, "-", "missing"])
    lines += table(rows) + [""]
    if bad:
        entries = ["`%s`, set %d, job %d: %s%s" % (
            name, number, job, result["outcome"], " after %.0f s" % result["seconds"] if "seconds" in result else "")
            for name, job, number, result in bad]
        lines += ["### Every result that is not a pass", ""]
        # Every entry is listed. The excerpts share what is left, or give way.
        left = SUMMARY_BYTES - len("\n".join(lines + entries).encode()) - 200
        limit = min(TAIL_BYTES, left // len(bad) - len("<pre></pre>\n\n\n"))
        if limit < TAIL_LEAST:
            lines += ["There are too many to show their logs here. The artifacts hold them.", ""]
        for entry, (name, job, number, result) in zip(entries, bad):
            if limit < TAIL_LEAST:
                lines.append("- " + entry)
                continue
            lines += [entry, ""]
            try:
                with open(os.path.join(where[job], result["log"])) as f:
                    text = escaped(f.read(), limit)
            except (KeyError, FileNotFoundError):
                text = "no log"
            lines += ["<pre>" + text + "</pre>", ""]
    text = "\n".join(lines) + "\n"
    if len(text.encode()) > SUMMARY_BYTES:
        text = text.encode()[:SUMMARY_BYTES].decode("utf-8", "ignore") + "\n\n**Cut here. The artifacts hold the rest.**\n"
    return text, good


def total(a):
    text, good = add_up(a.directory, a.jobs, a.sets)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text)
    return 0 if good else 1


def bounded(most):
    def number(text):
        if not re.fullmatch(r"[0-9]{1,4}", text) or not 1 <= int(text) <= most:
            raise argparse.ArgumentTypeError("must be a number from 1 to %d" % most)
        return int(text)
    return number


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("plan")
    p.add_argument("--jobs", type=bounded(MAX_JOBS), required=True)
    p.add_argument("--sets", type=bounded(MAX_SETS), required=True)
    p = commands.add_parser("run")
    p.add_argument("--out", required=True, help="an empty or new directory for the results")
    p.add_argument("--sets", type=bounded(MAX_SETS), required=True)
    p.add_argument("--job", type=bounded(MAX_JOBS), default=1)
    p.add_argument("--run", default=str(int(time.time())), help="part of SIM_REPEAT. The same value reuses results")
    p.add_argument("--minutes", type=float, default=RUN_MINUTES,
                   help="start no set that could end later, default %(default)s")
    p.add_argument("--only", help="a regular expression for the names, for a try on your computer")
    p = commands.add_parser("total")
    p.add_argument("--jobs", type=bounded(MAX_JOBS), required=True)
    p.add_argument("--sets", type=bounded(MAX_SETS), required=True)
    p.add_argument("directory", help="holds results.json, or one directory with it per job")
    a = parser.parse_args(arguments)
    if a.command == "plan":
        print(json.dumps(list(range(1, a.jobs + 1))))
        return 0
    return run(a) if a.command == "run" else total(a)


if __name__ == "__main__":
    sys.exit(main())
