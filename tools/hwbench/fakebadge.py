# SPDX-License-Identifier: Apache-2.0
"""A MicroPython REPL simulator on a pseudo-terminal.

`FakeBadge` stands in for a badge's USB serial REPL so the other bench
modules can be tested without hardware. It exposes a pty through a symlink
at `link_path`; bytes written to that link arrive as host input, and the
simulator's output (banner, echoes, program results) can be read back from
it. The byte protocol follows the friendly REPL and the raw REPL of
MicroPython, closely enough for the bench drivers.
"""

import contextlib
import io
import os
import select
import threading
import time
import tty

BANNER = "MicroPython v1.25.0 on 2026-12-10; FakeBadge with RP2350"


class _Machine:
    """The `machine` object preloaded into the badge namespace."""

    def __init__(self, badge):
        self._badge = badge

    def reset(self):
        # reboot() runs its work in its own helper thread, so the reader
        # thread does not block or join itself.
        self._badge.reboot()

    def bootloader(self):
        # disconnect() joins the reader thread, so it must not run on it.
        threading.Thread(target=self._badge.disconnect, daemon=True).start()


class FakeBadge:
    """Simulates a board's USB serial REPL on a pseudo-terminal."""

    def __init__(self, link_path, banner=BANNER):
        self.link_path = link_path
        self.banner = banner
        self.boot_text = "ZenibaOS: boot\r\n"
        self.app_running = False
        machine = _Machine(self)
        real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) else __builtins__.__import__

        def _import(name, *args, **kwargs):
            # `import machine` on the badge gives the simulator's machine.
            if name == "machine":
                return machine
            return real_import(name, *args, **kwargs)

        builtins = dict(__builtins__ if isinstance(__builtins__, dict) else vars(__builtins__))
        builtins["__import__"] = _import
        self.namespace = {"machine": machine, "__builtins__": builtins}
        self._mode = "friendly"
        self._line = ""
        self._raw = bytearray()
        self._received = bytearray()
        self._write_lock = threading.Lock()
        self._master = None
        self._slave = None
        self._thread = None
        self._conn_stop = None

    # -- connection handling ------------------------------------------------

    def start(self):
        """Create the pty, publish the link and greet like a fresh board."""
        self._open_connection()
        self.emit(self.banner + "\r\n" + ">>> ")
        return self

    def connect(self):
        """Plug back in: a new pty and link, but no banner."""
        self._open_connection()
        return self

    def disconnect(self):
        """Simulate unplugging: drop the link, close the pty, stop the thread."""
        self._teardown()

    def stop(self):
        """Tear the simulator down. Safe to call twice."""
        self._teardown()

    def _open_connection(self):
        master, slave = os.openpty()
        tty.setraw(slave)
        self._master = master
        self._slave = slave
        self._mode = "friendly"
        self._line = ""
        self._raw = bytearray()
        self._make_link()
        stop = threading.Event()
        self._conn_stop = stop
        thread = threading.Thread(
            target=self._read_loop, args=(master, stop), daemon=True
        )
        self._thread = thread
        thread.start()

    def _make_link(self):
        self._remove_link()
        os.symlink(os.ttyname(self._slave), self.link_path)

    def _remove_link(self):
        try:
            if os.path.lexists(self.link_path):
                os.unlink(self.link_path)
        except OSError:
            pass

    def _teardown(self):
        stop = self._conn_stop
        if stop is not None:
            stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._close_fds()
        self._remove_link()
        self._thread = None
        self._conn_stop = None

    def _close_fds(self):
        for attr in ("_master", "_slave"):
            fd = getattr(self, attr)
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                setattr(self, attr, None)

    # -- badge side I/O -----------------------------------------------------

    def emit(self, text):
        """Write text to the badge side of the link, as board output."""
        data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
        with self._write_lock:
            master = self._master
            if master is None:
                return
            try:
                os.write(master, data)
            except OSError:
                pass

    def received(self):
        """All bytes the badge has received from the host, across connections."""
        return bytes(self._received)

    def reboot(self):
        """Hard reset: drop the link, wait, bring a new one up and boot."""

        def _reboot():
            self.disconnect()
            time.sleep(0.2)
            self.connect()
            self.emit(self.boot_text + ">>> ")

        threading.Thread(target=_reboot, daemon=True).start()

    # -- reader thread and REPL protocol ------------------------------------

    def _read_loop(self, master, stop):
        while not stop.is_set():
            try:
                readable, _, _ = select.select([master], [], [], 0.05)
                if not readable:
                    continue
                data = os.read(master, 4096)
            except OSError:
                break
            if not data:
                break
            self._received.extend(data)
            self._handle(data)

    def _handle(self, data):
        for byte in data:
            if self._mode == "raw":
                self._feed_raw(byte)
            else:
                self._feed_friendly(byte)

    def _feed_friendly(self, byte):
        if byte == 0x03:  # Ctrl-C
            self._line = ""
            if self.app_running:
                self.app_running = False
                self.emit(
                    "Traceback (most recent call last):\r\n"
                    '  File "main.py", line 1\r\n'
                    "KeyboardInterrupt: \r\n"
                    ">>> "
                )
            else:
                self.emit("\r\nKeyboardInterrupt: \r\n>>> ")
        elif byte == 0x04:  # Ctrl-D
            if not self._line:
                self.emit(
                    "MPY: soft reboot\r\n"
                    + self.banner
                    + '\r\nType "help()" for more information.\r\n>>> '
                )
        elif byte == 0x01:  # Ctrl-A: enter the raw REPL
            self._mode = "raw"
            self._raw = bytearray()
            self.emit("\r\nraw REPL; CTRL-B to exit\r\n>")
        elif byte == 0x02:  # Ctrl-B
            self.emit(
                "\r\n" + self.banner + '\r\nType "help()" for more information.\r\n>>> '
            )
        elif byte == 0x7F:  # backspace
            if self._line:
                self._line = self._line[:-1]
                self.emit("\x08 \x08")
        elif byte == 0x0D:  # carriage return: run the line
            self.emit("\r\n")
            if self._line:
                source = self._line
                self._line = ""
                output, error = self._execute(source)
                self.emit(output)
                self.emit(error)
            self.emit(">>> ")
        elif byte == 0x09 or byte >= 0x20:  # printable and tab
            self._line += chr(byte)
            self.emit(bytes([byte]))
        # Any other byte is ignored.

    def _feed_raw(self, byte):
        if byte == 0x01:  # Ctrl-A: re-enter raw mode
            self.emit("\r\nraw REPL; CTRL-B to exit\r\n>")
        elif byte == 0x02:  # Ctrl-B: back to the friendly REPL
            self._mode = "friendly"
            self._raw = bytearray()
            self.emit(
                "\r\n" + self.banner + '\r\nType "help()" for more information.\r\n>>> '
            )
        elif byte == 0x03:  # Ctrl-C: drop the pending source
            self._raw = bytearray()
        elif byte == 0x04:  # Ctrl-D: run the source, or soft reboot when empty
            if self._raw:
                source = bytes(self._raw).decode("utf-8", "replace")
                self._raw = bytearray()
                self.emit("OK")
                output, error = self._execute(source, echo=False)
                self.emit(output)
                self.emit("\x04")
                self.emit(error)
                self.emit("\x04")
                self.emit(">")
            else:
                self.emit("OK\r\nMPY: soft reboot\r\nraw REPL; CTRL-B to exit\r\n>")
        else:
            self._raw.append(byte)

    def _execute(self, source, echo=True):
        """Run source in the namespace; return (captured output, error text).
        The friendly REPL echoes an expression's value; the raw REPL, like
        MicroPython's, runs the source as a file and echoes nothing."""
        captured = io.StringIO()
        error = ""
        try:
            with contextlib.redirect_stdout(captured):
                if not echo:
                    exec(compile(source, "<stdin>", "exec"), self.namespace)
                    return captured.getvalue().replace("\n", "\r\n"), error
                try:
                    value = eval(source, self.namespace)
                    if value is not None:
                        print(repr(value))
                except SyntaxError:
                    exec(compile(source, "<stdin>", "exec"), self.namespace)
        except Exception as exc:
            error = (
                "Traceback (most recent call last):\r\n"
                '  File "<stdin>", line 1, in <module>\r\n'
                + f"{type(exc).__name__}: {exc}\r\n"
            )
        return captured.getvalue().replace("\n", "\r\n"), error