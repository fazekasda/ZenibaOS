# SPDX-License-Identifier: Apache-2.0
# A module of the package, so that the app is more than one file.


def of(z):
    total = 0
    for i in range(4):
        total = (total * 31 + sum(z.read("assets/data%d.bin" % i))) & 0xFFFFFFFF
    return total
