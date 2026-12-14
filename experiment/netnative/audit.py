#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact audit for the netnative experiment image (task N03).

The netnative image is the V1 candidate with its board and version
identity strings renamed to "netnative". The audit proves the rename
against the candidate it derives from, without rewriting either image:

  * identity: picotool names the netnative version string in the UF2
    and no V1 string; the netnative ELF carries the netnative board
    name and not the candidate's, and the candidate keeps its own;
  * layout: experiment/storage/layout.py accepts both images' ELF and
    UF2 pairs against the V1 flash layout;
  * V1 digest stability: the candidate UF2 digests to the value the
    current-build table of docs/v1-qualification.md records, and the
    netnative UF2 digest differs from it;
  * size: the netnative image is no larger than the candidate's and at
    most SIZE_DELTA_MAX bytes smaller, the identity strings' share.

Writes report.txt and picotool.txt to --out. Exits 1 on any failed
check. The runtime library and the Arm/soft-float ABI belong to the
abiCheck target, not this audit.
"""

import argparse
import hashlib
import pathlib
import re
import subprocess
import sys

# The current-build table of docs/v1-qualification.md records this UF2
# digest for the V1 candidate. The frozen sources must keep building it.
V1_UF2_SHA256 = "4b10b217c03ac8934a3f2bb691ad135f87fbf753d521f879d62803f2a8f1deeb"
V1_BOARD = b"Pimoroni Tufty 2350 (ZenibaOS V1 candidate)"
NN_BOARD = b"Pimoroni Tufty 2350 (ZenibaOS netnative)"
V1_VERSION = "bw-1.29.0-gc-zenibaos-v1-candidate"
NN_VERSION = "bw-1.29.0-gc-zenibaos-netnative"
# The rename shrinks the board and version strings. The image may be at
# most that much smaller, and never larger.
SIZE_DELTA_MAX = 24

report = []
failures = []
picotool_text = []


def check(ok, label, detail=""):
    line = f"{'ok  ' if ok else 'FAIL'}  {label}"
    if detail:
        line += f"  {detail}"
    print(line)
    report.append(line)
    if not ok:
        failures.append(label)
    return ok


def run(cmd):
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return proc.returncode, proc.stdout + proc.stderr


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def finish(out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.txt").write_text("\n".join(report) + "\n")
    (out_dir / "picotool.txt").write_text("\n".join(picotool_text))
    return 1 if failures else 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True, type=pathlib.Path,
                   help="the netnative image derivation")
    p.add_argument("--candidate", required=True, type=pathlib.Path,
                   help="the V1 candidate image derivation")
    p.add_argument("--layout", required=True, type=pathlib.Path,
                   help="experiment/storage/layout.py")
    p.add_argument("--layout-header", required=True, type=pathlib.Path,
                   help="firmware/storage/zeniba_layout.h")
    p.add_argument("--out", required=True, type=pathlib.Path)
    args = p.parse_args()

    nn_uf2 = args.image / "zenibaos-netnative.uf2"
    nn_elf = args.image / "zenibaos-netnative.elf"
    cand_uf2 = args.candidate / "zenibaos-v1-candidate.uf2"
    cand_elf = args.candidate / "zenibaos-v1-candidate.elf"

    for path in (nn_uf2, nn_elf, cand_uf2, cand_elf):
        check(path.is_file(), f"artifact exists: {path}")
    if failures:
        return finish(args.out)

    # Identity: picotool names the image in its UF2.
    nn_rc, nn_info = run(["picotool", "info", "-a", str(nn_uf2)])
    cand_rc, cand_info = run(["picotool", "info", "-a", str(cand_uf2)])
    picotool_text.append(f"== netnative: {nn_uf2}\n{nn_info}")
    picotool_text.append(f"== candidate: {cand_uf2}\n{cand_info}")
    check(nn_rc == 0, "picotool info succeeds on the netnative UF2")
    check(cand_rc == 0, "picotool info succeeds on the candidate UF2")
    check(re.search(rf"^ version:\s+{re.escape(NN_VERSION)}\s*$", nn_info, re.M)
          is not None, "picotool names the netnative version string")
    check(V1_VERSION not in nn_info,
          "netnative UF2 carries no V1 version string")
    check(re.search(rf"^ version:\s+{re.escape(V1_VERSION)}\s*$", cand_info, re.M)
          is not None, "candidate keeps its V1 version string")

    # Identity: the board name lives in the linked ELF.
    nn_blob = nn_elf.read_bytes()
    cand_blob = cand_elf.read_bytes()
    check(NN_BOARD in nn_blob,
          "netnative ELF carries the netnative board name")
    check(V1_BOARD not in nn_blob,
          "netnative ELF carries no V1 board name")
    check(V1_BOARD in cand_blob,
          "candidate ELF carries the V1 board name")
    check(NN_BOARD not in cand_blob,
          "candidate ELF carries no netnative board name")

    # Layout: both images against the V1 flash layout, one run.
    rc, layout_out = run([
        sys.executable, str(args.layout),
        "--layout", str(args.layout_header),
        "--elf", str(nn_elf), "--uf2", str(nn_uf2),
        "--elf", str(cand_elf), "--uf2", str(cand_uf2),
    ])
    check(rc == 0, "both images fit the V1 flash layout")
    uses = [int(m) for m in re.findall(r"firmware use: (\d+) bytes", layout_out)]
    check(len(uses) == 2, "layout.py reports one firmware use per image",
          str(uses))
    if len(uses) == 2:
        check(uses[0] <= uses[1],
              "netnative firmware use is no larger than the candidate's",
              f"{uses[0]} <= {uses[1]} bytes")

    # V1 digest stability: the candidate still builds the qualified
    # image, and the rename produces a different digest.
    nn_sha, cand_sha = sha256(nn_uf2), sha256(cand_uf2)
    check(cand_sha == V1_UF2_SHA256,
          "candidate UF2 digest matches docs/v1-qualification.md", cand_sha)
    check(nn_sha != cand_sha,
          "netnative UF2 digest differs from the V1 digest", nn_sha)

    # Size: the rename only shrinks identity strings.
    nn_elf_size, cand_elf_size = nn_elf.stat().st_size, cand_elf.stat().st_size
    delta = cand_elf_size - nn_elf_size
    check(0 <= delta <= SIZE_DELTA_MAX,
          "netnative ELF is no larger and within the identity-string delta",
          f"{delta} bytes smaller (max {SIZE_DELTA_MAX})")
    check(nn_uf2.stat().st_size <= cand_uf2.stat().st_size,
          "netnative UF2 is no larger than the candidate's")

    report.append("")
    report.append(f"candidate UF2  sha256 {cand_sha}  {cand_uf2.stat().st_size} bytes")
    report.append(f"netnative UF2  sha256 {nn_sha}  {nn_uf2.stat().st_size} bytes")
    report.append(f"candidate ELF  {cand_elf_size} bytes")
    report.append(f"netnative ELF  {nn_elf_size} bytes  ({delta} bytes smaller)")
    if len(uses) == 2:
        report.append(f"firmware use    netnative {uses[0]} bytes, candidate {uses[1]} bytes")

    return finish(args.out)


if __name__ == "__main__":
    sys.exit(main())