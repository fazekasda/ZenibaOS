# SPDX-License-Identifier: Apache-2.0
# An on_exit that never returns ends after its 500 ms.
import zeniba


def bye():
    print('stop: bye')
    while True:
        pass


zeniba.on_exit(bye)
print('stop: call')
while True:
    pass
