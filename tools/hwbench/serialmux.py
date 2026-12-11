# SPDX-License-Identifier: Apache-2.0
"""Serial port multiplexer for the hwbench validation bench.

Owns one badge USB serial port for a whole bench session. The badge reboots
and re-enumerates often, so the device path disappears and comes back,
sometimes under a different name: the mux resolves the device path (or glob)
on every reopen attempt, keeps the port in raw mode, and logs every byte with
timestamps as JSON Lines (see tools/hwbench/README.md). A Unix stream socket
accepts control requests (write, mark, status, stop) while the port is owned.

Python 3 standard library only.
"""

import argparse
import base64
import errno
import glob
import json
import os
import select
import signal
import socket
import sys
import termios
import threading
import time
import tty

_GLOB_CHARS = set("*?[")
_READ_SIZE = 4096
_SELECT_TIMEOUT = 0.05


class Mux:
    """Owns a serial port and serves control requests over a Unix socket."""

    def __init__(self, device, log_path, sock_path, reopen_interval=0.2,
                 partial_ms=50):
        self._device = device
        self._log_path = log_path
        self._sock_path = sock_path
        self._reopen_interval = reopen_interval
        self._partial_s = partial_ms / 1000.0
        self._lock = threading.Lock()
        self._stopped = False
        # Port state, touched only from run().
        self._fd = None
        self._path = None
        self._next_open = 0.0
        # Log state.
        self._log_fd = None
        # Receive line assembly.
        self._rxbuf = b""
        self._line_t = 0.0
        self._line_m = 0.0
        self._last_m = 0.0
        # Control sockets: fileno -> (socket, input buffer).
        self._srv = None
        self._clients = {}
        # Counters for status.
        self._rx_bytes = 0
        self._tx_bytes = 0

    # -- lifecycle ---------------------------------------------------------

    def run(self):
        """Run the select loop in the calling thread until stopped."""
        self._log_fd = os.open(self._log_path,
                               os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.unlink(self._sock_path)
        except FileNotFoundError:
            pass
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(self._sock_path)
        os.chmod(self._sock_path, 0o600)
        self._srv.listen(8)
        self._srv.setblocking(False)
        try:
            self._loop()
        finally:
            self._cleanup()

    def stop(self):
        """Ask run() to return. Thread-safe."""
        with self._lock:
            self._stopped = True

    def _cleanup(self):
        self._close_port_quietly()
        for sock, _ in self._clients.values():
            try:
                sock.close()
            except OSError:
                pass
        self._clients.clear()
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass
            self._srv = None
        try:
            os.unlink(self._sock_path)
        except (FileNotFoundError, OSError):
            pass
        if self._log_fd is not None:
            try:
                os.close(self._log_fd)
            except OSError:
                pass
            self._log_fd = None

    # -- main loop ---------------------------------------------------------

    def _loop(self):
        while not self._stopped:
            now = time.monotonic()
            if self._fd is None and now >= self._next_open:
                self._try_open(now)
            if self._fd is not None and not os.path.exists(self._path):
                self._close_port("gone")
                now = time.monotonic()
            rlist = [self._srv]
            if self._fd is not None:
                rlist.append(self._fd)
            rlist.extend(sock for sock, _ in self._clients.values())
            try:
                readable, _, _ = select.select(rlist, [], [], _SELECT_TIMEOUT)
            except InterruptedError:
                continue
            for item in readable:
                fd = item if isinstance(item, int) else item.fileno()
                if fd == self._srv.fileno():
                    self._accept()
                elif self._fd is not None and fd == self._fd:
                    self._read_port()
                elif fd in self._clients:
                    self._read_client(fd)
            self._flush_partial(time.monotonic())

    # -- port --------------------------------------------------------------

    def _resolve(self):
        """Resolve the device path or glob to an existing path, or None."""
        if any(c in self._device for c in _GLOB_CHARS):
            matches = sorted(glob.glob(self._device))
            return matches[0] if matches else None
        if os.path.exists(self._device):
            return self._device
        return None

    def _try_open(self, now):
        path = self._resolve()
        if path is None:
            self._next_open = now + self._reopen_interval
            return
        try:
            fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError:
            self._next_open = now + self._reopen_interval
            return
        try:
            tty.setraw(fd, termios.TCSANOW)
        except termios.error:
            pass
        self._fd = fd
        self._path = path
        self._rxbuf = b""
        self._next_open = now + self._reopen_interval
        self._write_record("ev", "open %s" % path)

    def _close_port(self, reason):
        if self._fd is None:
            return
        try:
            os.close(self._fd)
        except OSError:
            pass
        self._fd = None
        self._path = None
        # A partial line can be the last output before a reset: log it.
        self._flush_partial(float("inf"))
        self._next_open = time.monotonic() + self._reopen_interval
        self._write_record("ev", "close %s" % reason)

    def _close_port_quietly(self):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
            self._flush_partial(float("inf"))
        self._path = None

    def _read_port(self):
        try:
            data = os.read(self._fd, _READ_SIZE)
        except OSError as e:
            reason = errno.errorcode.get(e.errno, str(e.errno))
            self._close_port(reason)
            return
        if not data:
            self._close_port("eof")
            return
        self._rx_bytes += len(data)
        self._ingest(data)

    def _ingest(self, data):
        """Split received bytes into lines and log each complete one."""
        t = time.time()
        m = time.monotonic()
        if not self._rxbuf:
            self._line_t, self._line_m = t, m
        self._last_m = m
        self._rxbuf += data
        while b"\n" in self._rxbuf:
            line, _, self._rxbuf = self._rxbuf.partition(b"\n")
            if line.endswith(b"\r"):
                line = line[:-1]
            self._write_record("rx", line.decode("utf-8",
                                                 errors="backslashreplace"),
                               t=self._line_t, m=self._line_m, p=False)
            # Bytes after this newline arrived in the same read.
            self._line_t, self._line_m = t, m

    def _flush_partial(self, now):
        if self._rxbuf and (now - self._last_m) >= self._partial_s:
            text = self._rxbuf.decode("utf-8", errors="backslashreplace")
            self._rxbuf = b""
            self._write_record("rx", text, t=self._line_t,
                               m=self._line_m, p=True)

    # -- log ---------------------------------------------------------------

    def _write_record(self, d, s, t=None, m=None, p=None):
        if d in ("tx", "ev") and self._rxbuf:
            self._flush_partial(time.monotonic())
        rec = {"t": time.time() if t is None else t,
               "m": time.monotonic() if m is None else m,
               "d": d,
               "s": s}
        if p is not None:
            rec["p"] = p
        line = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
        os.write(self._log_fd, line)

    def _log_size(self):
        return os.fstat(self._log_fd).st_size

    # -- control socket ----------------------------------------------------

    def _accept(self):
        sock, _ = self._srv.accept()
        sock.setblocking(False)
        self._clients[sock.fileno()] = (sock, b"")

    def _read_client(self, fd):
        sock, buf = self._clients[fd]
        try:
            data = sock.recv(4096)
        except OSError:
            data = b""
        if not data:
            self._close_client(fd)
            return
        buf += data
        while b"\n" in buf:
            line, _, buf = buf.partition(b"\n")
            reply = self._handle_request(line)
            if reply is not None:
                self._send(sock, json.dumps(reply, ensure_ascii=False) + "\n")
        self._clients[fd] = (sock, buf)

    def _close_client(self, fd):
        sock, _ = self._clients.pop(fd, (None, None))
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    @staticmethod
    def _send(sock, text):
        data = text.encode("utf-8")
        while data:
            try:
                data = data[sock.send(data):]
            except BlockingIOError:
                select.select([], [sock], [], 1.0)

    def _handle_request(self, line):
        try:
            obj = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as e:
            return {"ok": False, "error": "bad JSON: %s" % e}
        if not isinstance(obj, dict):
            return {"ok": False, "error": "request must be a JSON object"}
        op = obj.get("op")
        if op == "write":
            return self._op_write(obj)
        if op == "mark":
            self._write_record("ev", "mark %s" % obj.get("label", ""))
            return {"ok": True, "offset": self._log_size()}
        if op == "status":
            return {"ok": True,
                    "connected": self._fd is not None,
                    "path": self._path,
                    "log": self._log_path,
                    "offset": self._log_size(),
                    "rx_bytes": self._rx_bytes,
                    "tx_bytes": self._tx_bytes}
        if op == "stop":
            self._write_record("ev", "stop")
            self.stop()
            return {"ok": True}
        return {"ok": False, "error": "unknown op: %r" % (op,)}

    def _op_write(self, obj):
        if self._fd is None:
            return {"ok": False, "error": "not connected"}
        try:
            data = base64.b64decode(obj.get("data", ""))
        except (ValueError, TypeError) as e:
            return {"ok": False, "error": "bad base64: %s" % e}
        try:
            n = self._write_port(data)
        except OSError as e:
            reason = errno.errorcode.get(e.errno, str(e.errno))
            self._close_port(reason)
            return {"ok": False, "error": reason}
        self._tx_bytes += n
        # "log" replaces the text of a write that carries a secret.
        text = obj.get("log")
        if not isinstance(text, str):
            text = data.decode("utf-8", errors="backslashreplace")
        self._write_record("tx", text)
        return {"ok": True, "n": n}

    def _write_port(self, data):
        """Write all bytes to the port, retrying on BlockingIOError."""
        total = 0
        view = memoryview(data)
        deadline = time.monotonic() + 2.0
        while view:
            try:
                n = os.write(self._fd, view)
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise OSError(errno.EAGAIN, "the port did not take the bytes")
                time.sleep(0.01)
                continue
            total += n
            view = view[n:]
        return total


def request(sock_path, obj, timeout=5.0):
    """Send one JSON request line and return the one reply line as a dict."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(sock_path)
        sock.sendall((json.dumps(obj) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("mux closed the connection")
            buf += chunk
        return json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
    finally:
        sock.close()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Own a badge serial port and log it as JSON Lines.")
    parser.add_argument("--device", required=True,
                        help="serial port path or glob pattern")
    parser.add_argument("--log", required=True, help="JSON Lines log path")
    parser.add_argument("--sock", required=True,
                        help="Unix control socket path")
    args = parser.parse_args(argv)
    mux = Mux(args.device, args.log, args.sock)
    signal.signal(signal.SIGTERM, lambda *_: mux.stop())
    mux.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())