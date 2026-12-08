# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for the P08 lifecycle gate that the S03 main.py runs once the
# storage is usable. Records that it ran.
ran = [0]


def main():
    ran[0] += 1
