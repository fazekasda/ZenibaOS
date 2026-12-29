#!/usr/bin/env python3
"""Reports the failures of nightly.yml as issues (task E23).

  ci/nightly.py report      run by the last job of nightly.yml, with `gh`

One open issue for each check. A failure opens it, and a later one adds a
comment to it. After somebody closed it, the next failure opens a new one.
Whatever is not a pass counts: a failure before the check, a time limit, a
cancelled job and one that never started.

The issue is found by the first line of its text, which is not visible on the
page, and only if github-actions[bot] opened it. So its title may be changed.

The log is data. It gets no terminal codes and no invisible characters, a limit
on its size, and a code fence longer than any run of backticks in it, so that
GitHub shows it as it is and makes no mention or link of it. Everything goes to
GitHub as JSON on the standard input of `gh`, and nothing goes through a shell.
"""

import json
import os
import re
import subprocess
import sys
import time

import scope

BOT = "github-actions[bot]"
TITLE = "Nightly failure: %s"
# GitHub refuses a text over 65,536 characters.
LOG_CHARACTERS = 16000
LOG_LINES = 120
LINE_CHARACTERS = 400
# The runner writes one of these when a step ends badly. What follows in the log
# is the cleaning up. A program can print an error of its own, so only these.
END = re.compile(
    r"##\[error\](Process completed with exit code|The operation was cancell?ed|The action .* has timed out"
    r"|The job has exceeded the maximum execution time|The job running on runner|The runner has received a shutdown"
    r"|The hosted runner)")
STAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+Z ?")


def clean(text):
    """Printable text only, without terminal codes."""
    text = re.sub(r"\x1b(\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)|.)", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(c if c.isprintable() or c in "\n\t" else "?" for c in text)


def useful_end(log):
    """The last lines of a job's log up to the end of the step that failed."""
    # On "\n" only: splitlines() also splits at characters that clean() replaces.
    lines = [STAMP.sub("", line) for line in log.replace("\r\n", "\n").split("\n")]
    last = next((n for n, line in enumerate(lines) if END.match(line)), None)
    if last is not None:
        # A time limit has two such lines, and the second one names it.
        while last + 1 < len(lines) and END.match(lines[last + 1]):
            last += 1
        lines = lines[:last + 1]
    lines = [line if len(line) <= LINE_CHARACTERS else line[:LINE_CHARACTERS] + " [cut]"
             for line in clean("\n".join(lines)).rstrip().split("\n")][-LOG_LINES:]
    while len(lines) > 1 and sum(len(line) + 1 for line in lines) > LOG_CHARACTERS:
        del lines[0]
    return "\n".join(lines)


def fenced(text):
    longest = max((len(run) for run in re.findall("`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return "%stext\n%s\n%s" % (fence, text, fence)


def code(text):
    """A name from GitHub, in the running text."""
    return "`%s`" % re.sub(r"[^A-Za-z0-9 .,_/:()-]", "?", text)[:200]


class GitHub:
    def __init__(self, repository):
        self.base = "repos/" + repository

    def call(self, path, *options, body=None):
        done = subprocess.run(("gh", "api", self.base + path) + options + (() if body is None else ("--input", "-")),
                              input=None if body is None else json.dumps(body).encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if done.returncode:
            raise OSError("gh api %s: %s" % (path, done.stderr.decode(errors="replace").strip()[:500]))
        return done.stdout.decode("utf-8", "replace")

    def pages(self, path, key=None):
        found = json.loads(self.call(path, "--paginate", "--slurp"))
        return [item for page in found for item in (page[key] if key else page)]

    def jobs(self, run, attempt):
        return self.pages("/actions/runs/%s/attempts/%s/jobs?per_page=100" % (run, attempt), "jobs")

    def log(self, job):
        path = "/actions/jobs/%d/logs" % job
        try:
            # Without this, `gh` refuses a log with colours. clean() removes them.
            return self.call(path, "--allow-escape-sequences")
        except OSError as e:
            if "unknown flag" not in str(e):
                raise
            return self.call(path)  # an older `gh`, which does not refuse

    def open_issues(self):
        return [issue for issue in self.pages("/issues?state=open&per_page=100") if "pull_request" not in issue]

    def create(self, title, body):
        return json.loads(self.call("/issues", body={"title": title, "body": body}))["html_url"]

    def comments(self, number):
        return self.pages("/issues/%d/comments?per_page=100" % number)

    def comment(self, number, body):
        return json.loads(self.call("/issues/%d/comments" % number, body={"body": body}))["html_url"]


def failures(needs, jobs, groups):
    """(name, job or None, what happened, note) for each check that did not pass.
    NEEDS: the results of the jobs in the workflow file. JOBS: name -> what
    GitHub's API says about it, or None if the API did not answer. That names the
    failed step, and a matrix has one result for all of its jobs."""
    plan = needs.get("plan", {}).get("result")
    expected = [("plan", "plan")] + ([(name, "check") for name in groups] if plan == "success" else [])
    expected.append(("sweep", "sweep"))
    bad = []
    for name, key in expected:
        job = (jobs or {}).get(name)
        # The API can fail, or name a job but not yet its result.
        result = (job or {}).get("conclusion") or needs.get(key, {}).get("result") or "unknown"
        lost = jobs is not None and job is None
        if result == "success" and not lost:
            continue
        what = {"failure": "It failed", "timed_out": "It reached its time limit", "skipped": "It never started",
                "cancelled": "A person or a time limit stopped it",
                }.get(result, "Its result is " + code(result))
        step = next((s["name"] for s in (job or {}).get("steps") or []
                     if s.get("conclusion") in ("failure", "cancelled", "timed_out")), None)
        if lost and result in ("success", "unknown"):
            what = "GitHub lists no job of it"
        what += " in the step %s." % code(step) if step else "."
        note = "So these did not run: %s." % ", ".join(code(group) for group in groups) if name == "plan" else ""
        bad.append((name, job, what, note))
    return bad


def marker(name):
    return "<!-- nightly-check: %s -->" % name


def mark_of_run(where):
    return "<!-- nightly-run: %s/%s -->" % (where["run"], where["attempt"])


def first_lines(body):
    return (body or "").replace("\r", "").split("\n")[:2]


def post(github, name, where, body):
    """Open the issue or add to it, and return what was done. Looks first: after
    an error the text of this run can be there all the same."""
    mine = [entry for entry in github.open_issues()
            if entry["user"]["login"] == BOT and first_lines(entry["body"])[0] == marker(name)]
    if not mine:
        return "opened " + github.create(TITLE % name, body)
    issue = min(mine, key=lambda entry: entry["number"])
    texts = [issue] + [entry for entry in github.comments(issue["number"]) if entry["user"]["login"] == BOT]
    if any(first_lines(entry["body"]) == [marker(name), mark_of_run(where)] for entry in texts):
        return "is already in issue %d" % issue["number"]
    return "added to " + github.comment(issue["number"], body)


def text(name, what, note, where, job, log):
    lines = [marker(name), mark_of_run(where), "The nightly check %s did not pass. %s %s" % (code(name), what, note), "",
             "- Commit: [%s](%s/commit/%s)" % (where["sha"][:12], where["repository"], where["sha"]),
             "- Run: %s/actions/runs/%s, attempt %s" % (where["repository"], where["run"], where["attempt"])]
    if job:
        lines.append("- Job: %s/actions/runs/%s/job/%d" % (where["repository"], where["run"], job["id"]))
    lines += ["", "The end of its log:" if log else "GitHub gave no log of it."]
    if log:
        lines += ["", fenced(log)]
    lines += ["", "Nothing repeats this run by itself. A failure in a later night adds a comment here while this issue"
              " is open. Close it when the cause is fixed or explained."]
    return "\n".join(line.rstrip() if "\n" not in line else line for line in lines)


def report(github, needs, groups, where, wait=None):
    """True if every failure is in an issue, and GitHub said which jobs ran."""
    wait = wait or time.sleep
    jobs = None
    planned = needs.get("plan", {}).get("result") == "success"
    names = ["plan", "sweep"] + (groups if planned else [])
    for pause in (5, 15, 0):
        try:
            jobs = {job["name"]: job for job in github.jobs(where["run"], where["attempt"])}
        except (OSError, ValueError, KeyError) as e:
            print("the list of jobs: %s" % e)
        if jobs is not None and all(jobs.get(name, {}).get("conclusion") for name in names):
            break
        wait(pause)
    bad = failures(needs, jobs, groups)
    done = jobs is not None
    if not done:
        print("::error::GitHub did not list the jobs, so nobody knows whether each check ran")
    elif not bad:
        print("every check passed")
    for name, job, what, note in bad:
        log = ""
        if job:
            # Only the download is tried again, never a check.
            for pause in (5, 15, 0):
                try:
                    log = useful_end(github.log(job["id"]))
                    break
                except OSError as e:
                    print("the log of %s: %s" % (name, e))
                    wait(pause)
        body = text(name, what, note, where, job, log)
        for pause in (5, 15, None):
            try:
                print("%s: %s" % (name, post(github, name, where, body)))
                break
            except (OSError, ValueError, KeyError) as e:
                print("could not report %s: %s" % (name, ascii(str(e))))
                if pause is None:
                    print("::error::no issue has the failure of %s" % name)
                    done = False
                else:
                    wait(pause)
    return done


def main(arguments):
    if arguments != ["report"]:
        raise SystemExit(__doc__)
    env = os.environ
    where = {"repository": "%s/%s" % (env["GITHUB_SERVER_URL"], env["GITHUB_REPOSITORY"]),
             "run": env["GITHUB_RUN_ID"], "attempt": env["GITHUB_RUN_ATTEMPT"], "sha": env["GITHUB_SHA"]}
    if not report(GitHub(env["GITHUB_REPOSITORY"]), json.loads(env["NEEDS"]), scope.nightly(), where):
        raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
