# SPDX-License-Identifier: Apache-2.0
# HOME ends an endless loop.
import zeniba


def bye():
    print('stop: bye')


zeniba.on_exit(bye)
print('stop: call')
while True:
    pass
