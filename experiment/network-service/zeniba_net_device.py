# SPDX-License-Identifier: Apache-2.0
#
# Tufty 2350 port of the ZenibaOS network service (task P07). It binds the
# service in zeniba_net.py to the pinned vendor stack:
#
#   association  network.WLAN(STA_IF), the CYW43 driver
#   DNS          _zeniba_net, a non-blocking wrapper of lwIP dns_gethostbyname
#   TCP          modlwip sockets, non-blocking
#   UDP          modlwip sockets, non-blocking, for the SNTP query (SET09A)
#   TLS          the `tls` module (mbedTLS), CERT_REQUIRED, SNI and hostname
#                check, trust anchor loaded from DER
#   clock        time.gmtime(), the always-on timer that mbedTLS also reads
#
# Every call here runs on core 0 from Service.poll(), join() or leave().
import errno
import os
import select
import socket
import time

import _thread
import _zeniba_net
import network
import tls

import zeniba_net as zn

# mbedTLS error codes (mbedtls/ssl.h, mbedtls/x509.h, mbedtls/net_sockets.h).
MBEDTLS_ERR_SSL_CONN_EOF = -0x7280
MBEDTLS_ERR_X509_CERT_VERIFY_FAILED = -0x2700

# CYW43 link status (network.WLAN.status()).
STAT_GOT_IP = 3
STAT_FAILED = (-1, -2, -3)  # fail, no network, bad auth


class Port:
    def __init__(self):
        self.wlan = network.WLAN(network.STA_IF)
        self._pollers = {}
        self._peers = {}  # id of a UDP socket -> its server's address
        # Radio power saving. Off by default: P08 measures radio servicing
        # gaps with it off, and HF10 leaves the choice to a later Power menu.
        self.power_save = False

    # -- time ------------------------------------------------------------------

    ticks_ms = staticmethod(time.ticks_ms)
    ticks_us = staticmethod(time.ticks_us)
    ticks_add = staticmethod(time.ticks_add)
    ticks_diff = staticmethod(time.ticks_diff)
    ticks_diff_us = staticmethod(time.ticks_diff)

    def utc_year(self):
        return time.gmtime()[0]

    def allocate_lock(self):
        return _thread.allocate_lock()

    # -- association -------------------------------------------------------------

    def join(self, config):
        w = self.wlan
        w.active(True)
        self._apply_pm()
        w.connect(config["ssid"], config.get("key", ""))

    def _apply_pm(self):
        # Power saving lengthens radio service gaps; P08 measures with it off.
        w = self.wlan
        try:
            w.config(pm=w.PM_POWERSAVE if self.power_save else w.PM_NONE)
        except (AttributeError, ValueError, OSError):
            pass

    def set_power_save(self, on):
        """Applies at once while the radio is on, and at every join."""
        self.power_save = bool(on)
        try:
            active = self.wlan.active()
        except (AttributeError, OSError):
            active = False
        if active:
            self._apply_pm()

    def leave(self):
        w = self.wlan
        try:
            w.disconnect()
        except OSError:
            pass
        # disconnect() returns before the driver reports the link down, and
        # lwIP keeps the old DHCP address until a new lease replaces it, so
        # WLAN.status() can still read 3 (got IP) for the network just left,
        # or read 3 right after the next association with the old address.
        # Releasing the lease clears the address at once (lwIP's
        # dhcp_release_and_stop sets it to 0.0.0.0); starting DHCP again
        # arms it for the next link up. Only while the radio is on: the
        # netif does not exist before active(True).
        try:
            if w.active():
                w.ipconfig(dhcp4=False)
                w.ipconfig(dhcp4=True)
        except (AttributeError, TypeError, ValueError, OSError):
            pass

    def link_up(self):
        return self.wlan.status() == STAT_GOT_IP

    def join_failed(self):
        return self.wlan.status() in STAT_FAILED

    def join_status(self):
        """The driver's link status: 1 joining, 2 no address yet, 3 up,
        -1 failed, -2 no network, -3 refused (CYW43_LINK_*)."""
        return self.wlan.status()

    def rssi(self):
        return self.wlan.status("rssi")

    def ip(self):
        return self.wlan.ifconfig()[0]

    # -- DNS ---------------------------------------------------------------------

    def dns_start(self, host):
        return _zeniba_net.dns_start(host)

    def dns_poll(self, token):
        """(0, None) pending, (1, "a.b.c.d") resolved, (-code, None) failed."""
        r = _zeniba_net.dns_poll(token)
        if r is None:
            return 0, None
        if isinstance(r, int):
            return (r if r < 0 else -1), None
        return 1, r

    def dns_cancel(self, token):
        _zeniba_net.dns_cancel(token)

    # -- TCP and TLS -------------------------------------------------------------

    def connect(self, addr, port):
        # A numeric address resolves in lwIP without a query.
        ai = socket.getaddrinfo(addr, port, 0, socket.SOCK_STREAM)[0][-1]
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.setblocking(False)
            try:
                s.connect(ai)
            except OSError as e:
                if e.errno != errno.EINPROGRESS:
                    raise
            p = select.poll()
            p.register(s, select.POLLOUT)
            self._pollers[id(s)] = p
        except BaseException:
            s.close()
            raise
        return s

    def connected(self, s):
        p = self._pollers.get(id(s))
        # MicroPython's poll entries may carry more than two fields.
        for entry in p.poll(0):
            ev = entry[1]
            if ev & (select.POLLERR | select.POLLHUP):
                raise OSError(errno.ECONNREFUSED)
            if ev & select.POLLOUT:
                del self._pollers[id(s)]
                return True
        return False

    def wrap_tls(self, s, host, ca_der):
        ctx = tls.SSLContext(tls.PROTOCOL_TLS_CLIENT)
        ctx.verify_mode = tls.CERT_REQUIRED
        # modtls takes the DER or PEM data positionally (no cadata keyword).
        ctx.load_verify_locations(ca_der)
        # server_hostname sets SNI and the name mbedTLS checks against the
        # certificate. The handshake runs inside the first send/recv.
        return ctx.wrap_socket(s, server_hostname=host, do_handshake_on_connect=False)

    def send(self, t, data):
        return t.write(data)  # None while the handshake or TCP would block

    def recv(self, t, n):
        try:
            return t.read(n)  # None would block, b"" end of stream
        except OSError as e:
            if e.args and e.args[0] == MBEDTLS_ERR_SSL_CONN_EOF:
                return b""
            raise

    # -- UDP ---------------------------------------------------------------------

    def random(self, n):
        return os.urandom(n)

    def udp_open(self, addr, port):
        """A non-blocking UDP socket connected to the numeric address `addr`.
        lwIP then drops datagrams from any other address or port, so they
        cannot fill modlwip's four-entry queue."""
        # No socket type: the pinned getaddrinfo() warns about SOCK_DGRAM.
        peer = socket.getaddrinfo(addr, port)[0][-1]
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setblocking(False)
            s.connect(peer)
            self._peers[id(s)] = peer
        except BaseException:
            s.close()
            raise
        return s

    def udp_send(self, s, data):
        return s.send(data)

    def udp_recv(self, s, n):
        """None when nothing is waiting, else (data, from_server). A longer
        datagram is cut to n bytes. The source is compared as well, because
        lwIP takes any sender on a socket connected to 0.0.0.0."""
        try:
            data, source = s.recvfrom(n)
        except OSError as e:
            if e.errno == errno.EAGAIN:
                return None
            raise
        return data, source == self._peers[id(s)]

    def close(self, s):
        self._pollers.pop(id(s), None)
        self._peers.pop(id(s), None)
        s.close()

    # -- errors ------------------------------------------------------------------

    def classify(self, e, phase):
        """Maps an exception raised during `phase` to (code, detail)."""
        if isinstance(e, ValueError) and phase in (zn.HANDSHAKE, zn.HEAD):
            # modtls raises ValueError with mbedtls_x509_crt_verify_info()
            # text when the certificate check fails.
            text = str(e)
            if "Common Name" in text or "CN" in text:
                return zn.ERR_CERT_NAME, 0
            if "expired" in text or "future" in text:
                return zn.ERR_CERT_TIME, 0
            return zn.ERR_CERT_CHAIN, 0
        code = e.args[0] if isinstance(e, OSError) and e.args else 0
        if not isinstance(code, int):
            code = 0
        if code == MBEDTLS_ERR_X509_CERT_VERIFY_FAILED:
            return zn.ERR_CERT_CHAIN, -code
        if phase in (zn.RESOLVING,):
            return zn.ERR_DNS, abs(code)
        if phase == zn.CONNECTING:
            return zn.ERR_CONNECT, abs(code)
        if phase == zn.HANDSHAKE:
            return zn.ERR_TLS, abs(code)
        if isinstance(e, MemoryError):
            return zn.ERR_IO, 0xFFFF
        return zn.ERR_IO, abs(code)
