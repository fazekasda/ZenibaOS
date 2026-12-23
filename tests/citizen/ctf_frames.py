#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Reads the frames in the log of test_ctf.py.

  ctf_frames.py <log> [--pictures DIR]

Every QR code that the CTF view showed is drawn as the panel shows it and read
by two decoders that share no code with cqr.py, ZXing-C++ and ZBar. Both must
find the address that the fixture expected, and no code may hold a nickname.
--pictures writes the fullest frame of each kind of screen as a PNG, to look
at. Prints "citizen ctf frames: ok" and exits 0 if all pass.
"""
import argparse
import importlib.util
import json
import os
import re
import sys

import numpy as np
import zxingcpp
from PIL import Image
from pyzbar import pyzbar

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ROUND = re.compile(r"https://[!-~]+/#(lease|cache|route)\.[0-9a-f]{8}")
CODES = 8  # at least this many different addresses
failures = []


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def painted(art, ops):
    board = art.Board()
    for name, *args in ops:
        getattr(board, name)(*args)
    return board


def decode(board):
    """What both decoders read in the whole frame, 2 x 2 for each pixel."""
    rgb = np.array(board.pixels, np.uint16).reshape(120, 160)
    red, green, blue = (rgb >> 11) * 255 // 31, (rgb >> 5 & 63) * 255 // 63, (rgb & 31) * 255 // 31
    grey = ((red * 30 + green * 59 + blue * 11) // 100).astype(np.uint8)
    image = np.kron(grey, np.ones((2, 2), np.uint8))
    return ([r.text for r in zxingcpp.read_barcodes(image)],
            [r.data.decode() for r in pyzbar.decode(Image.fromarray(image), symbols=[pyzbar.ZBarSymbol.QRCODE])])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log")
    ap.add_argument("--pictures", metavar="DIR")
    a = ap.parse_args()
    spec = importlib.util.spec_from_file_location("citizen_art", ROOT + "/tools/citizen_art.py")
    art = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(art)
    frames, codes = [], []
    with open(a.log, encoding="utf-8", errors="replace") as f:
        for line in f:
            for prefix, out in (("frame: ", frames), ("code: ", codes)):
                if line.startswith(prefix):
                    out.append(json.loads(line[len(prefix):]))
    for address, ops in codes:
        found = decode(painted(art, ops))
        check(found == ([address], [address]), "both decoders read %s (%r)" % (address, found))
        check("#" not in address or ROUND.fullmatch(address), "it has a round and a seed and nothing else")
    rounds = {address.split("#")[1].split(".")[0] for address, ops in codes if "#" in address}
    check(len(codes) >= CODES and rounds == {"lease", "cache", "route"}, "%d codes, of every round" % len(codes))
    wrong = decode(painted(art, codes[0][1])) if codes else None
    check(wrong and wrong[0] != [codes[-1][0]], "a code of another address is told apart")
    if a.pictures:
        os.makedirs(a.pictures, exist_ok=True)
        for kind, ops in frames:
            art.png(os.path.join(a.pictures, re.sub("[^A-Za-z0-9]+", "-", kind) + ".png"), painted(art, ops))
    print("%d kinds of screens, %d codes" % (len(frames), len(codes)))
    if failures:
        sys.exit("%d checks failed" % len(failures))
    print("citizen ctf frames: ok")


if __name__ == "__main__":
    main()
