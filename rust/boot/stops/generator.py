# SPDX-License-Identifier: Apache-2.0
# HOME ends a generator that a built-in takes from.
import zeniba


def bye():
    print('stop: bye')


zeniba.on_exit(bye)
print('stop: call')
any(x < 0 for x in range(1 << 29))
print('stop: back')
