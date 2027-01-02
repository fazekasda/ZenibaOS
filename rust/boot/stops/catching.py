# SPDX-License-Identifier: Apache-2.0
# HOME ends a loop that catches everything.
import zeniba


def bye():
    print('stop: bye')


zeniba.on_exit(bye)
print('stop: call')
while True:
    try:
        while True:
            pass
    except BaseException:
        pass
