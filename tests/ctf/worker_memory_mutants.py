# SPDX-License-Identifier: Apache-2.0
"""Runs test_worker_memory.py, then plants one defect at a time in a copy of
worker.py and requires the test to fail for the reason given.

  worker_memory_mutants.py MICROPYTHON STORE

MICROPYTHON is the unix port without the static buffer for exceptions, STORE
the folder of zeniba_ctfstore.py."""
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "../../apps/ctf")

# (label, [(old, new), ...], text of the test's last lines)
MUTANTS = (
    ("an award without a job",
     [("        job = Job(\"award\", rid)\n        self.jobs.append(job)\n        r = None\n        try:\n"
       "            r = self.game.submit(sid, id, kind, value, _ticks())\n        finally:\n"
       "            if r is None or r[0] != \"award\":\n                self.jobs.pop()\n",
       "        r = self.game.submit(sid, id, kind, value, _ticks())\n        if r[0] == \"award\":\n"
       "            job = Job(\"award\", rid)\n            self.jobs.append(job)\n")], "busy, but"),
    ("a job stays after a failed submission", [("            if r is None or r[0] != \"award\":\n                self.jobs.pop()\n",
                                                "            if r is not None and r[0] != \"award\":\n                self.jobs.pop()\n")], "Error"),
    ("the reply to a join is made last",
     [("        out = {\"sid\": 0, \"nick\": \"\", \"points\": 0}\n", ""),
      ("        self.sids[i], self.names[i], out[\"points\"] = r\n        out[\"sid\"], out[\"nick\"] = self.sids[i], self.names[i]\n        self.rev += 1\n        return out\n",
       "        self.sids[i], self.names[i], points = r\n        self.rev += 1\n        return {\"sid\": r[0], \"nick\": r[1], \"points\": points}\n")], "busy, but"),
    # The job stays and starts again. Whether a "busy" or the game count shows
    # it first depends on the layout of the heap.
    ("memory is needed after the game is made", [("        self.game = g\n", "        self.game = g\n        bytearray(4096)\n")], "games in one run"),
    ("no memory for the game is another season", [("            if no_memory(e):\n                return self.finish(job, ERR[\"busy\"])\n            self.scores, self.why = False, \"\"\n", "            self.scores, self.why = False, \"\"\n")], "Error"),
    ("no memory for committed() is a refusal",
     [("            self.game.committed(job.nick, job.id)\n            out", "            try:\n                self.game.committed(job.nick, job.id)\n"
       "            except MemoryError:\n                return self.finish(job, refused)\n            out")], "Error"),
    ("the job ends before its reply is made",
     [("            out = self.solved(job.sid, job.nick, job.id, job.value)\n            self.rev += 1\n            self.finish(job, out)\n",
       "            self.finish(job, None)\n            self.rev += 1\n            self.jobs.append(Job(\"mail\", 1))\n"
       "            self.finish(self.jobs[-1], self.solved(job.sid, job.nick, job.id, job.value))\n")], "Error"),
    ("the result is asked for twice", [("            job.value = self.store.result(job.n)\n            job.error = 0\n", "            job.value = self.store.result(job.n)\n            job.error = 0\n            bytearray(4096)\n")],
     "Error"),
    ("the errors that call() expects are put together when one arrives",
     [("        except REFUSED as e:\n", "        except (OSError, ValueError) as e:\n")], "an error of the store was lost"),
    ("no memory in a tick stops the worker", [("            if not no_memory(e):\n                raise\n\n    def go", "            raise\n\n    def go")], "Error"),
    ("no memory in a request stops the worker", [("        if not no_memory(e):\n            raise\n        out = ERR[\"busy\"]\n", "        raise\n")], "Error"),
    ("the error for no memory needs memory", [("        out = ERR[\"busy\"]\n", "        out = {\"err\": \"busy\"}\n")], "Error"),
    ("no memory while the settings are read is a bad file",
     [("            s, bad = schema.parse(job.value[0])\n", "            try:\n                s, bad = schema.parse(job.value[0])\n"
       "            except MemoryError:\n                s, bad = None, (\"\", \"?\")\n")], "Error"),
    ("set answers args when memory runs out", [("        except ValueError:  # also without", "        except (ValueError, MemoryError):  # also without")], "reply "),
    ("memory is needed after a wrong try is counted", [("        return wrong\n", "        bytearray(4096)\n        return wrong\n")], "busy, but"),
    ("the reply to a set is made after the change",
     [("        out = {\"dirty\": not d == self.settings}\n        self.draft = d\n", "        self.draft = d\n        bytearray(4096)\n        out = {\"dirty\": not d == self.settings}\n")],
     "busy, but"),
    ("the reply to a revert is made after the change",
     [("            out = {\"dirty\": False}\n            self.draft = s\n            self.rev += 1\n            return out\n",
       "            self.draft = s\n            self.rev += 1\n            return {\"dirty\": False}\n")], "busy, but"),
    ("the store is taken before there is a job", [("            job = Job(\"settings\")\n            import zeniba_ctfstore\n\n            self.jobs.append(job)\n", "            import zeniba_ctfstore\n"),
                                                  ("            self.store = zeniba_ctfstore\n", "            self.store = zeniba_ctfstore\n            self.jobs.append(Job(\"settings\"))\n")], "Error"),
    ("the mailbox's limits are forgotten", [("            job = None\n            if hasattr", "            self.limits = False\n            job = None\n            if hasattr")], "reply "),
)


def run(source, tmp, micropython, store, number):
    label, edits, must = MUTANTS[number] if number >= 0 else ("", (), "test_worker_memory: ok")
    for old, new in edits:
        if source.count(old) != 1:
            return "pattern found %d times: %r" % (source.count(old), old)
        source = source.replace(old, new)
    # The paths that the port sees are relative: their length is a part of what
    # is on its heap, and a temporary folder's name has no fixed length.
    name = str(number)
    app = os.path.join(tmp, name)
    os.mkdir(app)
    for module in ("game.py", "live.py", "ranges.py", "relay.py", "rounds.py", "settings.py", "web.py", "zones.py"):
        shutil.copy(os.path.join(APP, module), app)
    with open(os.path.join(app, "worker.py"), "w") as f:
        f.write(source)
    p = subprocess.run([micropython, "-X", "heapsize=1M", "test_worker_memory.py", name, "store"],
                       cwd=tmp, capture_output=True, text=True, timeout=1800)
    lines = (p.stdout + p.stderr).splitlines()
    if number < 0:
        # The figures differ a little from run to run: only on the console.
        print("\n".join([line for line in lines if not line.startswith("figure: ")]).replace(tmp, "<tmp>"))
        print("\n".join([line for line in lines if line.startswith("figure: ")]), file=sys.stderr)
    if (p.returncode == 0) != (number < 0) or must not in " ".join(lines[-2:]):
        return "exit %d without %r\n%s" % (p.returncode, must, "\n".join(lines[-12:]))
    return None


def main(micropython, store):
    with open(os.path.join(APP, "worker.py")) as f:
        source = f.read()
    workers = int(os.environ.get("NIX_BUILD_CORES") or 0) or os.cpu_count()
    micropython = os.path.abspath(micropython)
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(workers) as pool:
        shutil.copy(os.path.join(HERE, "test_worker_memory.py"), tmp)
        os.mkdir(os.path.join(tmp, "store"))
        shutil.copy(os.path.join(store, "zeniba_ctfstore.py"), os.path.join(tmp, "store"))
        results = list(pool.map(lambda n: run(source, tmp, micropython, store, n), range(-1, len(MUTANTS))))
    for (label, edits, must), problem in zip((("the worker itself", (), ""),) + MUTANTS, results):
        print("%s  %s" % ("ok  " if problem is None else "FAIL", label))
        if problem:
            print(problem)
    caught = results[1:].count(None)
    print("mutants: %d caught of %d" % (caught, len(MUTANTS)))
    return 0 if results.count(None) == len(results) else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
