# SPDX-License-Identifier: Apache-2.0
"""Plays a sound when a P08 run asks the operator for a press.

In the P08 lifecycle run a person must press button A within 20 seconds
of one console line and button HOME within 12 seconds of another, and a
relayed prompt arrives too late. This module follows the bench's serial
log (JSON Lines, one object per line) and plays a sound for each cue,
repeated every `repeat_s` until the badge has logged the press or the
time limit has passed.

`Cues` is a pure state machine over console lines: `line()` reacts to
one line and `tick()` decides when to repeat, with no I/O and no clock
of its own. `follow()` drives it over a log file and calls a `play`
callback for each cue. The command line renders the cues to WAV files
and plays them with the first audio player on the host.

Standard library only. The command line:

    cue.py --log FILE [--timeout 300] [--test]
"""

import argparse
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave

# Cue name to a list of (frequency_hz, seconds) notes. Frequency 0 is
# near-silence: some audio outputs sleep during true silence and
# swallow the first sound.
SOUNDS = {
    "start": [(0, 0.6), (330, 0.25), (0, 0.1), (330, 0.25)],
    "a": [(0, 0.15), (880, 0.9), (0, 0.2)],
    "home": [(0, 0.15), (600, 0.2), (0, 0.12), (600, 0.2),
             (0, 0.12), (600, 0.2), (0, 0.12)],
    "end": [(0, 0.15), (520, 0.25), (780, 0.4)],
}

_FADE = 200  # samples of linear fade at both ends of a note

# The press of A ends the waiting on this line, the press of HOME on
# the other.
_PRESS_A = " press mask=16"
_PRESS_HOME = " home_press "


def write_wav(path, notes, rate=22050):
    """Writes `notes` as a mono 16-bit WAV file at `path`.

    Each note is a sine of amplitude 0.45 with a linear fade of 200
    samples at both ends. Frequency 0 is a 60 Hz sine of amplitude
    0.02 instead of true silence, so audio outputs that sleep during
    silence do not swallow the first sound.
    """
    frames = bytearray()
    for freq, seconds in notes:
        n = int(round(seconds * rate))
        if freq == 0:
            freq, amp = 60.0, 0.02
        else:
            amp = 0.45
        fade = min(_FADE, n // 2)
        for i in range(n):
            v = amp * math.sin(2 * math.pi * freq * i / rate)
            if i < fade:
                v *= i / fade
            elif i >= n - fade:
                v *= (n - i) / fade
            sample = int(round(v * 32767))
            frames += struct.pack("<h", max(-32768, min(32767, sample)))
    with wave.open(path, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(bytes(frames))


class Cues:
    """The cue state machine: no I/O, no clock, only `line` and `tick`.

    `line(text, now)` takes one console line from the badge and `now`
    in seconds and returns the name of the sound to play now, or None.
    `tick(now)` returns the waiting cue's name when `repeat_s` has
    passed since it was last returned and its time limit has not, else
    None; after the limit the waiting ends.
    """

    def __init__(self, repeat_s=2.0):
        self.repeat_s = repeat_s
        self.waiting = None      # "a", "home" or None
        self.finished = False
        self._deadline = None    # monotonic seconds the waiting ends at
        self._next = None        # monotonic seconds of the next repeat

    def line(self, text, now):
        """React to one console line; return the sound name or None."""
        if " BEGIN run=" in text:
            self._cancel()
            return "start"
        if "ACTION press A" in text:
            self.waiting = "a"
            self._deadline = now + 17
            self._next = now + self.repeat_s
            return "a"
        if "ACTION press HOME" in text:
            self.waiting = "home"
            self._deadline = now + 12
            self._next = now + self.repeat_s
            return "home"
        if self.waiting == "a" and _PRESS_A in text:
            self._cancel()
            return None
        if self.waiting == "home" and _PRESS_HOME in text:
            self._cancel()
            return None
        if " END run=" in text:
            self._cancel()
            self.finished = True
            return "end"
        return None

    def tick(self, now):
        """Return the waiting cue's name for a repeat, or None."""
        if self.waiting is None:
            return None
        if now >= self._deadline:
            self._cancel()
            return None
        if now >= self._next:
            self._next = now + self.repeat_s
            return self.waiting
        return None

    def _cancel(self):
        self.waiting = None
        self._deadline = None
        self._next = None


def player():
    """The first of pw-play, paplay and aplay on the host, or None."""
    for name in ("pw-play", "paplay", "aplay"):
        found = shutil.which(name)
        if found is not None:
            return found
    return None


def follow(log_path, timeout_s, play, clock=time.monotonic,
           sleep=time.sleep, cues=None):
    """Follow the serial log and call `play(name)` for each cue.

    Starts at the end of `log_path`: lines already in the log are
    ignored. Only `rx` records count. A record whose JSON is not
    complete yet (no trailing newline) is kept and completed later.
    Returns True when the run finished, False on timeout.
    """
    if cues is None:
        cues = Cues()
    deadline = clock() + timeout_s
    pending = b""
    with open(log_path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        while True:
            now = clock()
            if now >= deadline:
                return False
            data = pending + handle.read()
            # What follows the last newline is a line still being written.
            cut = data.rfind(b"\n") + 1
            complete, pending = data[:cut], data[cut:]
            for raw in complete.split(b"\n"):
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    record = json.loads(raw)
                except ValueError:
                    continue
                if record.get("d") != "rx":
                    continue
                name = cues.line(record.get("s", ""), now)
                if name is not None:
                    play(name)
            if cues.finished:
                return True
            name = cues.tick(now)
            if name is not None:
                play(name)
            if not complete:
                sleep(0.03)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="cue.py",
        description="Play a sound for each press the P08 run asks of "
                    "the operator, until the badge logs the press.")
    parser.add_argument("--log", required=True, help="the serial log")
    parser.add_argument("--timeout", type=float, default=300,
                        help="give up after this many seconds (default 300)")
    parser.add_argument("--test", action="store_true",
                        help="play all four sounds in order and exit")
    args = parser.parse_args(argv)

    found = player()
    if found is None:
        print("cue: no audio player (tried pw-play, paplay, aplay)",
              file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        paths = {}
        for name, notes in SOUNDS.items():
            paths[name] = os.path.join(tmp, name + ".wav")
            write_wav(paths[name], notes)

        if args.test:
            for name in ("start", "a", "home", "end"):
                subprocess.Popen([found, paths[name]],
                                 stderr=subprocess.DEVNULL).wait()
            return 0

        running = []

        def play(name):
            print(f"{time.strftime('%H:%M:%S')} {name}", flush=True)
            running.append(subprocess.Popen([found, paths[name]],
                                            stderr=subprocess.DEVNULL))

        finished = follow(args.log, args.timeout, play)
        for proc in running:
            proc.wait()
        return 0 if finished else 2


if __name__ == "__main__":
    sys.exit(main())
