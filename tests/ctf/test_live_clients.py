# SPDX-License-Identifier: Apache-2.0
"""The live rounds as a laptop plays them, through the worker's real handlers
(badge_site.py): urllib for HTTP, a UDP socket for the relay and dnspython for
DNS. Two players solve all three. The check ctf-page-tests runs this file."""

import json
import socket
import urllib.error
import urllib.request

import dns.message
import dns.query
import dns.rdatatype

import badge_site

SIX = [{"id": id, "points": 10} for id in ("lease", "cache", "route", "relay", "ranges", "zones")]
BASE = "http://192.168.4.1"


class Player:
    def __init__(self, badge, nick, token):
        self.open = urllib.request.build_opener(urllib.request.ProxyHandler({"http": badge.proxy})).open
        self.token = token
        self.me = self.post("/api/join", {"nick": nick})
        self.seeds = {item[0]: item[3] for item in self.me["ch"]}

    def fetch(self, path, method="GET", body=None, headers=()):
        """(status, headers, body) of one request without a cookie."""
        request = urllib.request.Request(BASE + path, body, dict(headers), method=method)
        try:
            with self.open(request, timeout=10) as reply:
                return reply.status, reply.headers, reply.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def post(self, path, value):
        headers = {"Cookie": "ctf=" + self.token, "Origin": BASE}
        return json.loads(self.fetch(path, "POST", json.dumps(value).encode(), headers)[2])

    def answer(self, id, text):
        return self.post("/api/answer", {"id": id, "seed": self.seeds[id], "answer": text})


def ranges_marks(player):
    path = "/ranges/" + player.seeds["ranges"]
    while True:
        status, headers, body = player.fetch(path, "HEAD")
        assert status == 200 and body == b"" and headers["Accept-Ranges"] == "bytes", status
        size, tag, data = int(headers["Content-Length"]), headers["ETag"], b""
        while len(data) < size:
            status, headers, body = player.fetch(path, headers={"Range": "bytes=%d-%d" % (len(data), len(data) + 511),
                                                                "If-Match": tag})
            if status == 412:
                break
            assert status == 206 and headers["ETag"] == tag, status
            data += body
        else:
            return "".join(line[-1] for line in data.decode().split("\n")[:-1])


def relay_text(player, addresses):
    seed = player.seeds["relay"]
    parts = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(5)

        def take():
            data = s.recv(1024).decode().strip()
            head, _, text = data.partition(" ")
            if "/" in head:
                parts[int(head.split("/")[0])] = text
            return data

        s.sendto(("HELLO %s\n" % seed).encode(), addresses[4210])
        while take() != "END 12":
            pass
        for n in range(1, 13):
            if n not in parts:
                s.sendto(("AGAIN %s %d\n" % (seed, n)).encode(), addresses[4210])
                take()
    return "".join(parts[n] for n in range(1, 13))


def zones_receipt(player, addresses):
    def ask(port, name, kind):
        return dns.query.udp(dns.message.make_query(name, kind), addresses[port][0], 5, addresses[port][1])

    name = "_parcel._tcp.%s.example." % player.seeds["zones"]
    referral = ask(5300, name, "SRV")
    assert not referral.answer and referral.authority[0].rdtype == dns.rdatatype.NS
    alias = ask(5301, name, "SRV").answer[0]
    assert alias.rdtype == dns.rdatatype.CNAME
    services = ask(5300, alias[0].target, "SRV").answer[0]
    target = min(services, key=lambda r: r.priority).target
    path = ask(5300, target, "TXT").answer[0][0].strings[0].decode()
    assert path.startswith("path=/zones/")
    status, _, body = player.fetch(path[5:])
    assert status == 200
    return body.decode().split()[-1]


def main():
    badge = badge_site.Badge({p.name: p.read_bytes() for p in (badge_site.APP / "www").iterdir()},
                             challenges=SIX)
    try:
        addresses = badge.udp()
        players = [Player(badge, nick, token * 32) for nick, token in (("Ada", "1"), ("Bob", "2"))]
        for player in players:
            points = 0
            for id, solve in (("ranges", ranges_marks), ("relay", lambda p: relay_text(p, addresses)),
                              ("zones", lambda p: zones_receipt(p, addresses))):
                text = solve(player)
                assert player.answer(id, "nonsense")["ok"] is False
                points += 10
                reply = player.answer(id, text)
                assert reply["ok"] and reply["points"] == points and reply["flag"].startswith("CTF{"), (id, reply)
                print("ok %s by %s" % (id, player.me["nick"]))
        assert badge.store.players == {"Ada": ["ranges", "relay", "zones"], "Bob": ["ranges", "relay", "zones"]}
    finally:
        badge.close()
    print("test_live_clients: ok")


if __name__ == "__main__":
    main()
