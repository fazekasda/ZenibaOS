# SPDX-License-Identifier: Apache-2.0
# N64: the znet.request HTTP/HTTPS client binding on the unix port with real
# plain and verified-TLS lwIP peers. Prints case_<name>: ok for each case and
# "http client: ok" last. A failing case prints FAIL <name>: <reason>.

import gc
import sys
import znet
import _zhtest as zt

EAGAIN = 11
EACCES = 13
EBADF = 9
EIO = 5
ENOMEM = 12
ECANCELED = 125
ETIMEDOUT = 110

FIxtures = sys.argv[1] if len(sys.argv) > 1 else None


def check(cond, msg="check failed"):
    if not cond:
        raise AssertionError(msg)


def clean(leaf=None):
    zt.reset()
    zt.set_anchor(0)
    zt.set_clock(True)
    zt.server_leaf(zt.LEAF_GOOD if leaf is None else leaf)


def configure(status=200, headers=b"", body=b"", chunked=False, close_delimited=False,
              omit_body=False, stall=False, pace=700):
    zt.configure(status, headers, body, chunked, close_delimited, omit_body, stall, pace)


def drive_done(req, max_steps=20000):
    for _ in range(max_steps):
        if req.done():
            return True
        zt.step()
    return False


def get_result(req, max_steps=20000):
    for _ in range(max_steps):
        try:
            return req.result()
        except OSError as e:
            if len(e.args) and e.args[0] == EAGAIN:
                zt.step()
                continue
            raise
    raise AssertionError("result did not become ready")


def expect_error(fn, code, msg="wrong error"):
    try:
        fn()
    except OSError as e:
        if not len(e.args) or e.args[0] != code:
            raise AssertionError("%s: got %r want %d" % (msg, e.args, code))
        return
    raise AssertionError("%s: no error" % msg)


def expect_value_error(fn, msg="expected ValueError"):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError("%s: no ValueError" % msg)


def read_all(resp, chunk=137, max_steps=200000):
    out = bytearray()
    for _ in range(max_steps):
        buf = bytearray(chunk)
        n = resp.readinto(buf)
        if n is None:
            zt.step()
            continue
        if n == 0:
            return bytes(out)
        check(0 < n <= chunk, "readinto returned %d" % n)
        out.extend(buf[:n])
    raise AssertionError("download did not finish")


def make_get(url, **kw):
    return znet.request("GET", url, **kw)


def expect_request_prefix(req_bytes, prefix):
    check(req_bytes is not None, "no request bytes")
    check(req_bytes.startswith(prefix), "request prefix mismatch: %r" % req_bytes[:len(prefix)])


# ---- cases -----------------------------------------------------------------

def case_plain_get():
    clean()
    body = b"hello plain http\n"
    configure(200, b"X-A: one\r\nX-B: two words\r\n", body)
    req = make_get("http://plain.test:8080/a/b?x=1", headers={"X-Test": "abc"})
    try:
        resp = get_result(req)
        check(resp.status == 200, "status %d" % resp.status)
        check(resp.header("x-a") == b"one", "header x-a")
        check(resp.header("X-B") == b"two words", "header X-B")
        check(resp.header("missing") is None, "absent header")
        hs = resp.headers
        check((b"X-A", b"one") in hs and (b"X-B", b"two words") in hs, "headers tuple")
        check(read_all(resp, 5) == body, "body mismatch")
    finally:
        req.close()
    check(zt.accepted() == 1 and zt.requests() == 1, "wire count %d/%d" % (zt.accepted(), zt.requests()))
    expect_request_prefix(zt.request_bytes(0),
                          b"GET /a/b?x=1 HTTP/1.1\r\nHost: plain.test:8080\r\nX-Test: abc\r\n"
                          b"Connection: close\r\n\r\n")
    check(zt.request_len(0) == len(
        b"GET /a/b?x=1 HTTP/1.1\r\nHost: plain.test:8080\r\nX-Test: abc\r\n"
        b"Connection: close\r\n\r\n"), "request had extra bytes")


def case_verified_tls():
    clean()
    body = b"verified tls body"
    configure(200, b"X-Tls: yes\r\n", body)
    req = make_get("https://TLS.test:8443/secure?q=1", headers={"X-Test": "tls"})
    try:
        resp = get_result(req)
        check(resp.status == 200, "status")
        check(resp.header("X-TLS") == b"yes", "header")
        check(read_all(resp, 7) == body, "body")
    finally:
        req.close()
    check(zt.sni().lower() == "tls.test", "SNI %r" % zt.sni())
    check(zt.accepted() == 1 and zt.requests() == 1, "wire count")
    expect_request_prefix(zt.request_bytes(0),
                          b"GET /secure?q=1 HTTP/1.1\r\nHost: tls.test:8443\r\nX-Test: tls\r\n"
                          b"Connection: close\r\n\r\n")


def case_non_200_body():
    clean()
    body = b"missing page data"
    configure(404, b"X-Why: none\r\n", body)
    req = make_get("http://plain.test:8080/nope")
    try:
        resp = get_result(req)
        check(resp.status == 404, "status %d" % resp.status)
        check(resp.header("x-why") == b"none", "header")
        check(read_all(resp, 4) == body, "404 body")
    finally:
        req.close()
    check(zt.accepted() == 1 and zt.requests() == 1, "wire count")


def case_head_response():
    clean()
    configure(200, b"Content-Type: text/plain\r\n", b"", omit_body=True)
    req = znet.request("HEAD", "http://plain.test:8080/head")
    try:
        resp = get_result(req)
        check(resp.status == 200, "status")
        check(resp.header("content-length") == b"0", "length header")
        check(read_all(resp, 8) == b"", "HEAD has no body")
    finally:
        req.close()
    check(zt.request_bytes(0) ==
          b"HEAD /head HTTP/1.1\r\nHost: plain.test:8080\r\nConnection: close\r\n\r\n",
          "HEAD request %r" % zt.request_bytes(0))
    check(zt.accepted() == 1 and zt.requests() == 1, "wire count")


class ShortWriter:
    length = 5

    def readinto(self, buf):
        return 0


class Writer:
    def __init__(self, data, chunk=13):
        self.data = data
        self.chunk = chunk
        self.pos = 0
        self.length = len(data)

    def readinto(self, buf):
        n = min(self.chunk, self.length - self.pos, len(buf))
        if n <= 0:
            return 0
        buf[:n] = self.data[self.pos:self.pos + n]
        self.pos += n
        return n


def case_partial_upload_writer():
    clean()
    payload = bytes((i * 29 + 7) & 0xff for i in range(4000))
    configure(201, b"X-Got: 4000\r\n", b"created")
    zt.set_write_cap(11)
    writer = Writer(payload, chunk=13)
    req = znet.request("POST", "http://plain.test:8080/upload",
                       headers={"X-Upload": "stream"}, body=writer)
    try:
        resp = get_result(req)
        check(resp.status == 201, "status")
        check(resp.header("x-got") == b"4000", "header")
        check(read_all(resp, 64) == b"created", "reply body")
    finally:
        req.close()
    check(writer.pos == len(payload), "writer not drained")
    raw = zt.request_bytes(0)
    head = (b"POST /upload HTTP/1.1\r\nHost: plain.test:8080\r\nX-Upload: stream\r\n"
            b"Content-Length: 4000\r\nConnection: close\r\n\r\n")
    check(zt.request_len(0) == len(head) + len(payload), "request length %d" % zt.request_len(0))
    expect_request_prefix(raw, head)
    check(raw[len(head):] == payload, "upload body mismatch")
    check(zt.accepted() == 1 and zt.requests() == 1, "wire count")


def case_partial_download():
    clean()
    body = bytes((i * 17 + 3) & 0xff for i in range(6000))
    configure(200, b"Content-Type: application/octet-stream\r\n", body, pace=64)
    req = make_get("https://tls.test:8443/big")
    try:
        resp = get_result(req)
        check(resp.status == 200, "status")
        partials = 0
        blocked = 0
        out = bytearray()
        for _ in range(200000):
            buf = bytearray(137)
            n = resp.readinto(buf)
            if n is None:
                blocked += 1
                zt.step()
                continue
            if n == 0:
                break
            if n < 137:
                partials += 1
            out.extend(buf[:n])
        else:
            raise AssertionError("download did not finish")
        check(bytes(out) == body, "downloaded body mismatch")
        check(partials > 0 or blocked > 0, "no partial streaming observed")
    finally:
        req.close()
    check(zt.accepted() == 1 and zt.requests() == 1, "wire count")


def case_chunked_download():
    clean()
    body = b"chunk-one-" + bytes(range(60)) + b"-chunk-two-" + b"z" * 500
    configure(200, b"X-Chunk: yes\r\n", body, chunked=True, pace=97)
    req = make_get("http://plain.test:8080/chunked")
    try:
        resp = get_result(req)
        check(resp.status == 200, "status")
        check(resp.header("transfer-encoding") == b"chunked", "TE header")
        check(read_all(resp, 53) == body, "chunked body")
    finally:
        req.close()
    check(zt.accepted() == 1 and zt.requests() == 1, "wire count")


def case_close_delimited():
    clean()
    body = b"close-delimited body without a length" * 4
    configure(200, b"X-Close: yes\r\n", body, close_delimited=True, pace=31)
    req = make_get("https://tls.test:8443/close")
    try:
        resp = get_result(req)
        check(resp.status == 200, "status")
        check(read_all(resp, 41) == body, "close-delimited body")
    finally:
        req.close()
    check(zt.accepted() == 1 and zt.requests() == 1, "wire count")


def case_cancel_mid_download():
    clean()
    body = b"cancel-me-" * 1500
    configure(200, b"", body, pace=64)
    req = make_get("https://tls.test:8443/cancel")
    try:
        resp = get_result(req)
        got = 0
        for _ in range(20000):
            buf = bytearray(64)
            n = resp.readinto(buf)
            if n is None:
                zt.step()
                continue
            if n == 0:
                break
            got += n
            if got >= 200:
                break
        check(got >= 200, "did not receive partial body")
        resp.cancel()
        expect_error(lambda: resp.readinto(bytearray(8)), ECANCELED, "read after cancel")
        expect_error(req.result, ECANCELED, "result after cancel")
        for _ in range(400):
            zt.step()
        check(zt.requests() == 1, "more than one request on cancel")
        expect_error(req.result, ECANCELED, "result stayed cancelled")
    finally:
        req.close()
    check(zt.accepted() == 1, "accepted %d" % zt.accepted())


def case_cancel_mid_upload():
    clean()
    payload = b"u" * 4000
    configure(200, b"", b"ok", pace=700)
    zt.set_write_cap(5)
    req = znet.request("POST", "http://plain.test:8080/cancel-upload", body=payload)
    try:
        for _ in range(30):
            req.done()
            zt.step()
        check(not req.done(), "upload finished before cancel")
        req.cancel()
        for _ in range(100):
            zt.step()
        expect_error(req.result, ECANCELED, "result after cancel")
        raw = zt.request_bytes(0)
        check(raw is not None and len(raw) > 0, "head was not sent")
        check(len(raw) < len(b"POST /cancel-upload HTTP/1.1\r\n") + len(payload),
              "whole upload was sent before cancel")
        check(b"Content-Length: 4000" in raw, "head framing")
        check(zt.requests() == 1, "request count %d" % zt.requests())
        check(zt.accepted() == 1, "accepted %d" % zt.accepted())
        for _ in range(200):
            zt.step()
        check(len(zt.request_bytes(0)) == len(raw), "bytes after cancel")
        check(zt.requests() == 1, "second request after cancel")
    finally:
        req.close()


def case_timeout():
    clean()
    configure(200, b"", b"never", stall=True)
    req = znet.request("GET", "http://plain.test:8080/stall", timeout_ms=2000)
    try:
        for _ in range(400):
            if req.done():
                break
            zt.step(10)
        check(req.done(), "not done after timeout")
        expect_error(req.result, ETIMEDOUT, "timeout result")
        check(zt.requests() == 1, "stalled request count %d" % zt.requests())
        for _ in range(200):
            zt.step(10)
        check(zt.requests() == 1, "retry after timeout")
        check(zt.accepted() == 1, "accepted after timeout")
    finally:
        req.close()


def case_headers_validation():
    clean()
    configure(200, b"", b"x")
    bad_calls = [
        lambda: znet.request("GET", "ftp://plain.test:8080/"),
        lambda: znet.request("GET", "http://user@plain.test:8080/"),
        lambda: znet.request("GET", "http://plain.test:8080/a#frag"),
        lambda: znet.request("GET", "http://plain.test:0/"),
        lambda: znet.request("GET", "http://bad_host!:8080/"),
        lambda: znet.request("TRACE", "http://plain.test:8080/"),
        lambda: znet.request("GET", "http://plain.test:8080/", headers={"Host": "x"}),
        lambda: znet.request("GET", "http://plain.test:8080/", headers={"Content-Length": "1"}),
        lambda: znet.request("GET", "http://plain.test:8080/", headers={"Transfer-Encoding": "chunked"}),
        lambda: znet.request("GET", "http://plain.test:8080/", headers={"Connection": "keep-alive"}),
        lambda: znet.request("GET", "http://plain.test:8080/", headers={"X-A\r\nInjected": "x"}),
        lambda: znet.request("GET", "http://plain.test:8080/", headers={"X-A": "bad\r\nInjected: x"}),
        lambda: znet.request("GET", "http://plain.test:8080/", headers={"X-A": "bad\x00value"}),
        lambda: znet.request("GET", "http://plain.test:8080/", headers={"X-A": " padded"}),
        lambda: znet.request("GET", "http://plain.test:8080/", headers={"X-A": "v" * 300}),
        lambda: znet.request("GET", "http://plain.test:8080/",
                             headers={"H%02d" % i: "v" for i in range(17)}),
        lambda: znet.request("GET", "http://plain.test:8080/", body=b"not allowed"),
        lambda: znet.request("HEAD", "http://plain.test:8080/", body=b"not allowed"),
        lambda: znet.request("POST", "http://plain.test:8080/", body="text"),
        lambda: znet.request("GET", "http://plain.test:8080/", timeout_ms=0),
        lambda: znet.request("POST", "http://plain.test:8080/", body=ShortWriter()),
    ]
    for i, fn in enumerate(bad_calls):
        try:
            req = fn()
            req.close()
        except (ValueError, TypeError):
            pass
        else:
            raise AssertionError("bad call %d was accepted" % i)
    check(zt.accepted() == 0 and zt.requests() == 0, "invalid request reached peer")


def case_methods_and_framing():
    cases = [
        ("GET", b"hello", False, False),
        ("HEAD", b"hello", False, False),
        ("POST", b"hello", True, True),
        ("POST", b"hello", False, True),
        ("PUT", b"world", True, True),
        ("PATCH", b"world", False, True),
        ("DELETE", b"hello", False, False),
        ("DELETE", b"hello", True, True),
    ]
    for method, body, has_body, expect_cl in cases:
        clean()
        configure(200, b"", b"", omit_body=(method == "HEAD"))
        kwargs = {}
        if has_body:
            kwargs["body"] = body
        req = znet.request(method, "http://plain.test:8080/m", **kwargs)
        try:
            resp = get_result(req)
            check(resp.status == 200, "%s status" % method)
            check(read_all(resp, 32) == b"", "%s body" % method)
        finally:
            req.close()
        raw = zt.request_bytes(0)
        check(raw is not None, "%s no request" % method)
        check(raw.startswith(method.encode() + b" /m HTTP/1.1\r\n"), "%s line" % method)
        if expect_cl:
            want = b"Content-Length: %d\r\n" % (len(body) if has_body else 0)
            check(want in raw, "%s missing %r in %r" % (method, want, raw))
        else:
            check(b"Content-Length" not in raw, "%s unexpected length" % method)
        if has_body:
            head_end = raw.index(b"\r\n\r\n") + 4
            check(raw[head_end:] == body, "%s body bytes" % method)
        check(zt.accepted() == 1 and zt.requests() == 1, "%s wire count" % method)


def case_one_request_per_call():
    clean()
    configure(200, b"", b"ok")
    reqs = []
    try:
        for i in range(2):
            req = make_get("http://plain.test:8080/once")
            reqs.append(req)
            resp = get_result(req)
            check(resp.status == 200, "status %d" % i)
            check(read_all(resp, 8) == b"ok", "body %d" % i)
            req.close()
    finally:
        for req in reqs:
            req.close()
    check(zt.accepted() == 2, "accepted %d" % zt.accepted())
    check(zt.requests() == 2, "requests %d" % zt.requests())
    want = b"GET /once HTTP/1.1\r\nHost: plain.test:8080\r\nConnection: close\r\n\r\n"
    for i in range(2):
        check(zt.request_bytes(i) == want, "connection %d request %r" % (i, zt.request_bytes(i)))


def fail_closed(name, url, leaf, anchor, clock, expect_accept):
    clean(leaf)
    zt.set_anchor(anchor)
    zt.set_clock(clock)
    configure(200, b"", b"should not appear")
    req = make_get(url)
    try:
        for _ in range(20000):
            if req.done():
                break
            zt.step()
        check(req.done(), "%s not done" % name)
        expect_error(req.result, EACCES, "%s result" % name)
        for _ in range(100):
            zt.step()
        check(zt.requests() == 0, "%s sent a request" % name)
        if zt.accepted() > 0:
            check(zt.request_len(0) <= 0, "%s leaked request bytes" % name)
        check(zt.accepted() == expect_accept, "%s accepted %d want %d" %
              (name, zt.accepted(), expect_accept))
    finally:
        req.close()


def case_wrong_name_fail_closed():
    fail_closed("wrong name", "https://other.test:8443/", zt.LEAF_GOOD, 0, True, 1)


def case_untrusted_chain_fail_closed():
    fail_closed("untrusted chain", "https://tls.test:8443/", zt.LEAF_WRONGCA, 0, True, 1)


def case_expired_cert_fail_closed():
    fail_closed("expired cert", "https://tls.test:8443/", zt.LEAF_EXPIRED, 0, True, 1)


def case_unset_clock_fail_closed():
    fail_closed("unset clock", "https://tls.test:8443/", zt.LEAF_GOOD, 0, False, 0)


def case_bad_anchor_fail_closed():
    fail_closed("bad anchor", "https://tls.test:8443/", zt.LEAF_GOOD, 3, True, 1)


class ShrinkWriter:
    length = 32

    def readinto(self, buf):
        buf[:] = b""
        return 16


class ReadWriter:
    def __init__(self, data, chunk=13):
        self.data = data
        self.chunk = chunk
        self.pos = 0
        self.length = len(data)

    def read(self, n):
        take = min(self.chunk, n, self.length - self.pos)
        if take <= 0:
            return b""
        out = self.data[self.pos:self.pos + take]
        self.pos += take
        return out


class OverlongReadWriter:
    length = 10

    def __init__(self):
        self.calls = 0

    def read(self, n):
        self.calls += 1
        if self.calls == 1:
            return b"abcdef"
        return b"12345"


class OverlongReadintoWriter:
    length = 10

    def __init__(self):
        self.calls = 0

    def readinto(self, buf):
        self.calls += 1
        if self.calls == 1:
            buf[:6] = b"abcdef"
            return 6
        return len(buf) + 1


class HeaderMutatingWriter:
    def __init__(self, headers, data):
        self.headers = headers
        self.data = data
        self.length = len(data)
        self.pos = 0
        self.churn = []

    def readinto(self, buf):
        self.headers.clear()
        gc.collect()
        self.churn = [b"Z" * 9 for _ in range(80)] + [b"Y" * 10 for _ in range(80)]
        gc.collect()
        n = min(self.length - self.pos, len(buf))
        buf[:n] = self.data[self.pos:self.pos + n]
        self.pos += n
        return n


class SideEffectWriter:
    length = 4

    def __init__(self):
        self.calls = 0

    def readinto(self, buf):
        self.calls += 1
        buf[:4] = b"data"
        return 4


def dynamic_headers():
    name = b"X-" + bytes([68, 121, 110, 97, 109, 105, 99])
    value = b"keep-" + bytes([118, 97, 108, 117, 101])
    other = b"X-" + bytes([79, 116, 104, 101, 114])
    two = b"t" + b"wo"
    return {name: value, other: two}


def case_upload_writer_errors():
    clean()
    configure(200, b"", b"ok")
    expect_value_error(
        lambda: znet.request("POST", "http://plain.test:8080/u", body=ShrinkWriter()),
        "shrunk readinto buffer")
    expect_value_error(
        lambda: znet.request("POST", "http://plain.test:8080/u", body=OverlongReadWriter()),
        "overlong read after partial progress")
    expect_value_error(
        lambda: znet.request("POST", "http://plain.test:8080/u", body=OverlongReadintoWriter()),
        "overlong readinto after partial progress")
    check(zt.accepted() == 0 and zt.requests() == 0, "invalid writers reached peer")

    # Invalid headers are rejected before the writer's .length/readinto run.
    writer = SideEffectWriter()
    expect_value_error(
        lambda: znet.request("POST", "http://plain.test:8080/u",
                             headers={"X-Bad": "a\r\nb"}, body=writer),
        "invalid header invoked writer")
    check(writer.calls == 0, "writer side effect before header validation")
    check(zt.accepted() == 0 and zt.requests() == 0, "invalid header reached peer")


def case_upload_read_writer():
    clean()
    payload = bytes((i * 31 + 9) & 0xff for i in range(1200))
    configure(201, b"X-Got: 1200\r\n", b"created")
    zt.set_write_cap(17)
    writer = ReadWriter(payload, chunk=97)
    req = znet.request("POST", "http://plain.test:8080/read-upload",
                       headers={"X-Read": "yes"}, body=writer)
    try:
        resp = get_result(req)
        check(resp.status == 201, "status")
        check(read_all(resp, 64) == b"created", "reply body")
    finally:
        req.close()
    check(writer.pos == len(payload), "read writer not drained")
    raw = zt.request_bytes(0)
    head = (b"POST /read-upload HTTP/1.1\r\nHost: plain.test:8080\r\nX-Read: yes\r\n"
            b"Content-Length: 1200\r\nConnection: close\r\n\r\n")
    expect_request_prefix(raw, head)
    check(raw[len(head):] == payload, "read upload body mismatch")


def case_headers_mutation_gc():
    clean()
    configure(200, b"", b"ok")
    headers = dynamic_headers()
    writer = HeaderMutatingWriter(headers, b"hello")
    req = znet.request("POST", "http://plain.test:8080/mutate",
                       headers=headers, body=writer)
    try:
        resp = get_result(req)
        check(resp.status == 200, "status")
        check(read_all(resp, 8) == b"ok", "reply body")
    finally:
        req.close()
    check(headers == {}, "headers were not mutated")
    raw = zt.request_bytes(0)
    check(raw is not None, "no request")
    head_end = raw.index(b"\r\n\r\n") + 4
    head = raw[:head_end]
    check(head.startswith(b"POST /mutate HTTP/1.1\r\nHost: plain.test:8080\r\n"),
          "mutated header start %r" % head)
    check(b"X-Dynamic: keep-value\r\n" in head, "dynamic header lost %r" % head)
    check(b"X-Other: two\r\n" in head, "other header lost %r" % head)
    check(head.endswith(b"Content-Length: 5\r\nConnection: close\r\n\r\n"),
          "mutated framing %r" % head)
    check(raw[head_end:] == b"hello", "mutated body %r" % raw[head_end:])


def case_head_then_bad_body_same_packet():
    clean()
    zt.raw(b"HTTP/1.1 200 OK\r\nX-Keep: yes\r\nTransfer-Encoding: chunked\r\n\r\nZZ\r\n")
    req = make_get("http://plain.test:8080/badbody")
    try:
        resp = get_result(req)
        check(resp.status == 200, "status %d" % resp.status)
        check(resp.header("x-keep") == b"yes", "header after head+body fail")
        check((b"X-Keep", b"yes") in resp.headers, "headers after head+body fail")
        expect_error(lambda: resp.read(8), EIO, "read after malformed chunk")
        expect_error(lambda: resp.readinto(bytearray(8)), EIO, "readinto after malformed chunk")
        check(resp.status == 200, "status lost after body error")
        check(resp.header("x-keep") == b"yes", "header lost after body error")
    finally:
        req.close()


def case_head_then_truncated_eof():
    clean()
    raw = b"HTTP/1.1 200 OK\r\nX-Keep: yes\r\nContent-Length: 10\r\n\r\nabc"
    head_end = raw.index(b"\r\n\r\n") + 4
    zt.raw(raw, head_end)
    req = make_get("http://plain.test:8080/truncated")
    try:
        resp = get_result(req)
        check(resp.status == 200, "status %d" % resp.status)
        check(resp.header("x-keep") == b"yes", "header after head")
        got = bytearray()
        err = None
        for _ in range(20000):
            buf = bytearray(16)
            try:
                n = resp.readinto(buf)
            except OSError as e:
                err = e.args[0] if len(e.args) else None
                break
            if n is None:
                zt.step()
                continue
            if n == 0:
                break
            got.extend(buf[:n])
        check(err == EIO, "truncated EOF error %r" % (err,))
        check(bytes(got) == b"abc", "body before truncation %r" % bytes(got))
        check(resp.status == 200, "status lost after EOF failure")
        check(resp.header("x-keep") == b"yes", "header lost after EOF failure")
        check((b"X-Keep", b"yes") in resp.headers, "headers lost after EOF failure")
    finally:
        req.close()


def make_pending_requests(count):
    reqs = []
    for i in range(count):
        reqs.append(znet.request("GET", "http://plain.test:8080/p%d" % i))
    return reqs


def check_released_response(resp):
    expect_error(lambda: resp.read(4), EBADF, "old response read after release")
    expect_error(lambda: resp.readinto(bytearray(4)), EBADF, "old response readinto after release")
    expect_error(lambda: resp.header(b"x-a"), EBADF, "old response header after release")
    expect_error(lambda: resp.status, EBADF, "old response status after release")
    expect_error(lambda: resp.headers, EBADF, "old response headers after release")


def check_released_requests(reqs, resp=None):
    for r in reqs:
        expect_error(r.result, EBADF, "old result after release")
        expect_error(r.done, EBADF, "old done after release")
        expect_error(r.cancel, EBADF, "old cancel after release")
    if resp is not None:
        check_released_response(resp)


def make_response_and_pending():
    req0 = make_get("http://plain.test:8080/held")
    resp0 = get_result(req0)
    check(resp0.status == 200, "held response status")
    return [req0] + make_pending_requests(3), resp0


def case_owner_stop_releases_parsers():
    clean()
    configure(200, b"X-A: one\r\n", b"ok")
    zt.bind(0, 1)
    reqs, resp = make_response_and_pending()
    expect_error(lambda: znet.request("GET", "http://plain.test:8080/x"),
                 ENOMEM, "fifth parser slot")
    zt.owner_stopped(0, 1)
    check_released_requests(reqs, resp)
    reqs2 = make_pending_requests(4)
    for r in reqs:
        r.close()
    del reqs
    gc.collect()
    for r in reqs2:
        r.close()
    reqs3 = make_pending_requests(4)
    for r in reqs3:
        r.close()
    del reqs2, reqs3
    gc.collect()


def case_http_reset_releases_parsers():
    clean()
    configure(200, b"X-A: one\r\n", b"ok")
    zt.bind(0, 1)
    reqs, resp = make_response_and_pending()
    zt.http_reset()
    check_released_requests(reqs, resp)
    reqs2 = make_pending_requests(4)
    for r in reqs:
        r.close()
    del reqs
    gc.collect()
    for r in reqs2:
        r.close()
    del reqs2
    gc.collect()


def case_http_shutdown_releases_parsers():
    clean()
    configure(200, b"X-A: one\r\n", b"ok")
    zt.bind(0, 1)
    reqs, resp = make_response_and_pending()
    zt.http_shutdown()
    check_released_requests(reqs, resp)
    reqs2 = make_pending_requests(4)
    for r in reqs:
        r.close()
    del reqs
    gc.collect()
    for r in reqs2:
        r.close()
    del reqs2
    gc.collect()


def case_lifetime_close_cancel():
    clean()
    configure(200, b"X-A: one\r\n", b"body", pace=64)
    req = make_get("http://plain.test:8080/close-pending")
    req.close()
    check(req.closed, "closed flag")
    req.close()
    expect_error(req.done, EBADF, "done after close")
    expect_error(req.result, EBADF, "result after close")
    expect_error(req.cancel, EBADF, "cancel after close")

    clean()
    configure(200, b"X-A: one\r\n", b"body")
    req = make_get("http://plain.test:8080/close-response")
    resp = get_result(req)
    req.close()
    expect_error(lambda: resp.read(4), EBADF, "read after close")
    expect_error(lambda: resp.readinto(bytearray(4)), EBADF, "readinto after close")
    expect_error(lambda: resp.header(b"x-a"), EBADF, "header after close")
    expect_error(lambda: resp.cancel(), EBADF, "response cancel after close")
    expect_error(lambda: resp.status, EBADF, "status after close")
    expect_error(lambda: resp.headers, EBADF, "headers after close")

    clean()
    configure(200, b"X-A: one\r\n", b"cancel" * 1000, pace=64)
    req = make_get("http://plain.test:8080/cancel-response")
    resp = get_result(req)
    resp.cancel()
    expect_error(lambda: resp.read(4), ECANCELED, "read after cancel")
    expect_error(lambda: resp.readinto(bytearray(4)), ECANCELED, "readinto after cancel")
    expect_error(req.result, ECANCELED, "result after cancel")
    req.close()

    clean()
    configure(200, b"", b"body")
    req = make_get("http://plain.test:8080/response-close")
    resp = get_result(req)
    resp.close()
    expect_error(lambda: resp.read(4), EBADF, "read after response close")
    expect_error(lambda: resp.readinto(bytearray(4)), EBADF, "readinto after response close")
    expect_error(req.result, EBADF, "result after response close")
    req.close()


def main():
    if FIxtures is not None:
        zt.init(FIxtures)
    else:
        zt.init(sys.argv[1])
    zt.bind(0, 1)
    tests = [
        ("plain_get", case_plain_get),
        ("verified_tls", case_verified_tls),
        ("non_200_body", case_non_200_body),
        ("head_response", case_head_response),
        ("partial_upload_writer", case_partial_upload_writer),
        ("partial_download", case_partial_download),
        ("chunked_download", case_chunked_download),
        ("close_delimited", case_close_delimited),
        ("cancel_mid_download", case_cancel_mid_download),
        ("cancel_mid_upload", case_cancel_mid_upload),
        ("timeout", case_timeout),
        ("headers_validation", case_headers_validation),
        ("methods_and_framing", case_methods_and_framing),
        ("one_request_per_call", case_one_request_per_call),
        ("wrong_name_fail_closed", case_wrong_name_fail_closed),
        ("untrusted_chain_fail_closed", case_untrusted_chain_fail_closed),
        ("expired_cert_fail_closed", case_expired_cert_fail_closed),
        ("unset_clock_fail_closed", case_unset_clock_fail_closed),
        ("bad_anchor_fail_closed", case_bad_anchor_fail_closed),
        ("upload_writer_errors", case_upload_writer_errors),
        ("upload_read_writer", case_upload_read_writer),
        ("headers_mutation_gc", case_headers_mutation_gc),
        ("head_then_bad_body_same_packet", case_head_then_bad_body_same_packet),
        ("head_then_truncated_eof", case_head_then_truncated_eof),
        ("owner_stop_releases_parsers", case_owner_stop_releases_parsers),
        ("http_reset_releases_parsers", case_http_reset_releases_parsers),
        ("http_shutdown_releases_parsers", case_http_shutdown_releases_parsers),
        ("lifetime_close_cancel", case_lifetime_close_cancel),
    ]
    for name, fn in tests:
        try:
            fn()
        except Exception as e:
            print("FAIL %s: %s" % (name, e))
            sys.exit(1)
        print("case_%s: ok" % name)
    print("http client: ok")


main()
