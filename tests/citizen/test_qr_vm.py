# SPDX-License-Identifier: Apache-2.0
#
# Runs inside the MicroPython VM, on the unix port and on the QEMU Cortex-M
# port. test_qr.py puts SOURCE (the text of cqr.py), CASES (the payloads) and
# FRAMES (whether to print the framebuffers) in front of this file.
#
# The board stand-in is a framebuf.FrameBuffer: fill_rect() takes the
# arguments of _zeniba_board.fill() and is C code too, so the time of a draw
# includes a comparable cost per run. It has no present().
import binascii
import framebuf
import gc
import time

PAPER = 0x1234  # what the caller had on the screen


class Board:
    def __init__(self):
        self.pixels = bytearray(160 * 120 * 2)
        self.fb = framebuf.FrameBuffer(self.pixels, 160, 120, framebuf.RGB565)
        self.fill = self.fb.fill_rect


class Counting:
    def __init__(self):
        self.calls = 0

    def fill(self, x, y, w, h, color):
        self.calls += 1


class Failing:
    def fill(self, x, y, w, h, color):
        raise OSError(110)


def measure(call):
    # (result, microseconds, bytes allocated, bytes still held after a
    # collection). The collector is off during the call.
    gc.collect()
    gc.disable()
    before = gc.mem_alloc()
    t0 = time.ticks_us()
    result = call()
    us = time.ticks_diff(time.ticks_us(), t0)
    allocated = gc.mem_alloc() - before
    gc.enable()
    gc.collect()
    return result, us, allocated, gc.mem_alloc() - before


def load():
    scope = {"__name__": "cqr"}
    exec(compile(SOURCE, "cqr.py", "exec"), scope)  # noqa: F821
    return scope


scope, us, allocated, held = measure(load)
print("LOAD", us, allocated, held)
draw = scope["draw"]
board = Board()
draw(board, "warm up")  # creates the names a first call interns

for i, payload in enumerate(CASES):  # noqa: F821
    board.fb.fill(PAPER)
    ok, us, allocated, held = measure(lambda: draw(board, payload))
    counting = Counting()
    draw(counting, payload)
    print("CASE", i, ok, us, allocated, held, counting.calls)
    if FRAMES:  # noqa: F821
        print("FRAME", i, binascii.hexlify(board.pixels).decode())

counting = Counting()
for bad in (None, 7, b"https://example.org", "", "a" * 153, "a" * 5000, "https://example.org/é"):
    if draw(counting, bad) is not False or counting.calls:
        print("BAD refusal")
print("REFUSED", counting.calls)

try:
    draw(Failing(), "https://example.org")
    print("BAD board error swallowed")
except OSError:
    print("RAISED")

# Repeated draws hold no memory.
gc.collect()
first = gc.mem_alloc()
for _ in range(20):
    draw(board, CASES[-1])  # noqa: F821
gc.collect()
print("REPEAT", gc.mem_alloc() - first)

# The smallest free heap, of these, that the last payload draws in with the
# collector on. fill_heap() leaves about `spare` bytes.
def fill_heap(spare):
    ballast, size = [], 65536
    while size >= 256:
        gc.collect()
        if gc.mem_free() - size < spare:
            size //= 2
            continue
        try:
            ballast.append(bytearray(size))
        except MemoryError:
            size //= 2
    return ballast


for spare in (4096, 6144, 8192, 12288, 16384, 24576, 32768, 65536):
    gc.collect()
    ballast = fill_heap(spare)
    gc.collect()
    free = gc.mem_free()
    try:
        draw(board, CASES[-1])  # noqa: F821
        done = True
    except MemoryError:
        done = False
    ballast = None
    if done:
        print("SPARE", free)
        break
print("END")
