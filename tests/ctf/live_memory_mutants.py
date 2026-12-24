# SPDX-License-Identifier: Apache-2.0
"""Runs test_live_memory.py, then plants one defect at a time in a copy of
live.py or web.py and requires the test to fail for the reason given.

  live_memory_mutants.py MICROPYTHON STORE

MICROPYTHON is the unix port without the static buffer for exceptions, STORE
the folder of zeniba_ctfstore.py. As in worker_memory_mutants.py, the port
sees relative paths only."""
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "../../apps/ctf")
MODULES = ("game.py", "live.py", "ranges.py", "relay.py", "rounds.py", "settings.py", "web.py", "worker.py",
           "zones.py")

# (label, file, old, new, text of the test's last lines)
MUTANTS = (
    ("a datagram without memory ends the turn", "live.py",
     "                if not no_memory(e) and not isinstance(e, OSError):\n",
     "                if not isinstance(e, OSError):\n", "a datagram has let a lack of memory out"),
    ("sendto() without memory is not caught", "live.py",
     "            if no_memory(e):\n                return False\n            if isinstance",
     "            if isinstance", "has let a lack of memory out"),
    ("a request without memory is not kept", "web.py",
     "            if no_memory(e):\n                return None\n            if isinstance(e, OSError):\n",
     "            if isinstance(e, OSError):\n", "has let a lack of memory out"),
    ("the stream's timer is thought armed before it is", "live.py",
     "            z.after(max(1, wait), self.woke)\n            self.timer = True\n",
     "            self.timer = True\n            z.after(max(1, wait), self.woke)\n", "no timer of the stream"),
    ("the requests' timer is thought armed before it is", "web.py",
     "            z.after(TURN_MS, self.turned)\n            self.timer = True\n",
     "            self.timer = True\n            z.after(TURN_MS, self.turned)\n", "no timer of the requests"),
    ("the replies that wait are copied", "live.py",
     "        at = 0  # no copy", "        self.waiting[:]\n        at = 0  # no copy", "idle ports and a stream needs memory"),
    ("a look at a round needs memory", "live.py",
     "        made = self.made.get(sid)\n        if made is None:",
     "        bytearray(64)\n        made = self.made.get(sid)\n        if made is None:", "a round that is made needs memory"),
    ("a look at the streams needs memory", "live.py",
     "        for sid in self.streams:  # values() would need memory\n            s = self.streams[sid]\n",
     "        for s in self.streams.values():\n", "idle ports and a stream needs memory"),
    ("a request without memory to take it in raises", "web.py",
     "                return True\n        except Exception as e:  # noqa: BLE001\n            if not no_memory(e):\n",
     "                return True\n        except Exception as e:  # noqa: BLE001\n            if no_memory(e):\n",
     "a request without memory is closed"),
    ("a port is opened again", "live.py", "            if self.ends[i] is None:\n                self.ends[i] = znet",
     "            if True:\n                self.ends[i] = znet", "each port is opened once"),
    ("a port is left open", "live.py",
     "                self.ends[i].close()\n                self.ends[i] = None\n",
     "                if i:\n                    self.ends[i].close()\n                self.ends[i] = None\n",
     "no port is left open"),
    ("a stream is stored before its datagrams", "live.py",
     "                self.streams[sid] = Stream(to, round_.stream(), now)\n",
     "                st = self.streams[sid] = Stream(to, [], now)\n                st.datagrams = round_.stream()\n",
     "stream has left something half made"),
    ("the other replies that wait are dropped", "live.py",
     "                self.waiting.pop(at)\n", "                del self.waiting[at:]\n", "both replies are sent, in order"),
    ("a later reply that is refused again is dropped", "live.py",
     "                at += 1\n\n    def pump", "                if at:\n                    self.waiting.pop(at)\n                    continue\n                at += 1\n\n    def pump",
     "a flush that sends nothing keeps both replies"),
    ("close() needs memory before the ports are shut", "live.py",
     '        """Ends the ports, the streams and the rounds. It needs no memory."""\n',
     '        """Ends the ports, the streams and the rounds. It needs no memory."""\n        bytearray(64)\n',
     "close() shuts the ports without memory"),
    ("a close without memory is not caught", "web.py",
     "            if not isinstance(e, OSError) and not no_memory(e):\n", "            if not isinstance(e, OSError):\n",
     "the close of a request has let a lack of memory out"),
    ("a request without memory is forgotten", "web.py",
     "            soon = soon or end is None or item.stage >= WRITE and not end\n            if end:\n",
     "            soon = soon or end is None or item.stage >= WRITE and not end\n            if end is not False:\n",
     "a request was forgotten"),
)


def run(tmp, micropython, number):
    label, name, old, new, must = MUTANTS[number] if number >= 0 else ("", "", "", "", "test_live_memory: ok")
    folder = str(number)
    os.mkdir(os.path.join(tmp, folder))
    for module in MODULES:
        with open(os.path.join(APP, module)) as f:
            source = f.read()
        if module == name:
            if source.count(old) != 1:
                return "pattern found %d times: %r" % (source.count(old), old)
            source = source.replace(old, new)
        with open(os.path.join(tmp, folder, module), "w") as f:
            f.write(source)
    p = subprocess.run([micropython, "-X", "heapsize=2M", "test_live_memory.py", folder, "store"],
                       cwd=tmp, capture_output=True, text=True, timeout=1800)
    lines = (p.stdout + p.stderr).splitlines()
    if number < 0:
        # The figures differ a little from run to run: only on the console.
        print("\n".join([line for line in lines if not line.startswith("figure: ")]))
        print("\n".join([line for line in lines if line.startswith("figure: ")]), file=sys.stderr)
    if (p.returncode == 0) != (number < 0) or must not in " ".join(lines[-2:]):
        return "exit %d without %r\n%s" % (p.returncode, must, "\n".join(lines[-12:]))
    return None


def main(micropython, store):
    micropython = os.path.abspath(micropython)
    workers = int(os.environ.get("NIX_BUILD_CORES") or 0) or os.cpu_count()
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(workers) as pool:
        for name in ("test_live_memory.py", "fake_znet.py"):
            shutil.copy(os.path.join(HERE, name), tmp)
        os.mkdir(os.path.join(tmp, "store"))
        shutil.copy(os.path.join(store, "zeniba_ctfstore.py"), os.path.join(tmp, "store"))
        results = list(pool.map(lambda n: run(tmp, micropython, n), range(-1, len(MUTANTS))))
    for label, problem in zip(["the worker itself"] + [m[0] for m in MUTANTS], results):
        print("%s  %s" % ("ok  " if problem is None else "FAIL", label))
        if problem:
            print(problem)
    caught = results[1:].count(None)
    print("mutants: %d caught of %d" % (caught, len(MUTANTS)))
    return 0 if results.count(None) == len(results) else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
