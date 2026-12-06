# SPDX-License-Identifier: Apache-2.0
"""Head parser checks under the MicroPython unix port, so the octet and
status-line checks use only bytes operations MicroPython has. The service
path is covered by test_service.py under CPython.

micropython mpy_head.py <dir with zeniba_net.py>"""

import sys

sys.path.insert(0, sys.argv[1])
import zeniba_net as zn  # noqa: E402

P = zn.ERR_PROTOCOL


class T:
    def __init__(self):
        self.status = 0
        self.headers = {}
        self.length = -1


CASES = [
    (b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nX-A: a\tb ", (zn.OK, 0)),
    (b"HTTP/1.0 200\r\ncontent-length:3", (zn.OK, 0)),
    (b"HTTP/1.1 200 \r\nContent-Length: 3", (zn.OK, 0)),
    (b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nX-A: a\nContent-Length: 9", (P, 2)),
    (b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nX-A: a\rTransfer-Encoding: chunked", (P, 2)),
    (b"HTTP/1.1 200 OK\nTransfer-Encoding: chunked\r\nContent-Length: 3", (P, 2)),
    (b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nX-A: a\x00b", (P, 2)),
    (b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nX-A: caf\xc3\xa9", (P, 2)),
    (b"HTTP/1.abc +200 OK\r\nContent-Length: 3", (P, 3)),
    (b"HTTP/2 200 OK\r\nContent-Length: 3", (P, 3)),
    (b"HTTP/1.1 +200 OK\r\nContent-Length: 3", (P, 4)),
    (b"HTTP/1.1 2000 OK\r\nContent-Length: 3", (P, 4)),
    (b"HTTP/1.1 200\tOK\r\nContent-Length: 3", (P, 4)),
    (b"HTTP/1.1 404 Nope\r\nContent-Length: 0", (zn.ERR_HTTP, 404)),
]

bad = 0
for head, want in CASES:
    t = T()
    got = tuple(zn.Service._parse_head(None, t, head))
    ok = got == want
    if ok and want[0] == zn.OK:
        ok = t.status == 200 and t.length == 3 and t.headers.get("content-length") == "3"
    if ok and want[0] == P:
        ok = t.status == 0 and t.length == -1 and not t.headers
    if not ok:
        bad += 1
        print("HEAD FAIL", head, got, want)
print("HEAD RESULT %s %d/%d" % ("FAIL" if bad else "PASS", len(CASES) - bad, len(CASES)))
