# SPDX-License-Identifier: Apache-2.0
# HOME ends json.loads of 64 KB.
import json
import zeniba


def bye():
    print('stop: bye')


zeniba.on_exit(bye)
text = json.dumps(list(range(11000)))
print('stop: %d bytes of json' % len(text))
while True:
    print('stop: call')
    json.loads(text)
    print('stop: back')
