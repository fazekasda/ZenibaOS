# SPDX-License-Identifier: Apache-2.0
# HOME ends a long sort with a key.
import zeniba


def bye():
    print('stop: bye')


def key(x):
    return -x


zeniba.on_exit(bye)
data = list(range(20000))
while True:
    print('stop: call')
    sorted(data, key=key)
    print('stop: back')
