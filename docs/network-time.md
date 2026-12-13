# Network time (SET09A)

The [network service](network-service.md) can ask a time server for the current UTC time. Task SET09A adds one SNTP query for system code. It does not set a clock, write the RTC, choose a server or start by itself, and it has no user interface. SET09B's [Date & time page](date-time.md) starts the query for Sync now and for auto sync, and decides what to do with the answer.

**The answer is not authenticated.** SNTP has no signature. The checks below stop a sender who cannot see the request, but anyone on the path can return any time they like, for example the access point, the DNS server or the time server. Read [Using the result](#using-the-result) before setting a clock from it.

## API

`Service.query_time()` in [`zeniba_net.py`](../experiment/network-service/zeniba_net.py) starts a query and returns a `TimeQuery`. The service's normal `poll()` runs it.

```python
q = svc.query_time("ntp.example")   # port 123
# later, after svc.poll()
q.result()    # None while it runs, then (code, detail)
q.utc()       # Unix seconds, or None
q.cancel()    # end it now
```

| Call | Meaning |
| --- | --- |
| `svc.query_time(host, port=123)` | Starts one query. `host` is a DNS name or an IPv4 address. Raises `ValueError` for a bad host or port. Raises `NetError` from a guest callback, while another query runs, or within 15 s of the last lookup. |
| `svc.time_wait_ms()` | Milliseconds left of those 15 s, 0 when they are over. |
| `q.result()` | `None` while the query runs, then `(code, detail)`. It never changes after that. |
| `q.utc()` | The current Unix time in whole seconds. The service adds the time that passed since it read the reply. `None` unless the code is `OK`, and `None` again 60 s after the reply, after the next `query_time()` and after `shutdown()`. |
| `q.rtt_ms` | Milliseconds from sending the request to reading the reply. `utc()` is behind the server's clock by at most this much, plus the rounding to a second. |
| `q.ignored` | Datagrams that did not answer this query. |
| `q.cancel()` | Ends a running query and releases its lookup and socket before it returns. Does nothing after the end. |

All of it is for system code on core 0, where `poll()` runs. `query_time()` and `cancel()` raise `NetError` when a guest callback calls them. The [guest facade](reference-apps.md) has no time call, and a worker gets neither the query nor its socket. As with the rest of the facade, this is a cooperative interface and not an isolation boundary.

A query ends exactly once, with one of the service's terminal codes:

| Code | Cause | Detail |
| --- | --- | --- |
| `OK` | A valid reply | 0 |
| `ERR_LINK` | The link is not up, was lost, or `leave()` or `join()` ran | link state |
| `ERR_DNS` | The lookup failed | lwIP or table error |
| `ERR_TIMEOUT` | 5 s passed | 2 during the lookup, 5 while waiting for the reply |
| `ERR_PROTOCOL` | The server's reply cannot be used | reason, see [Checks](#checks) |
| `ERR_IO` | A socket call failed | errno |
| `ERR_CANCELLED` | `cancel()` | 0 |
| `ERR_SHUTDOWN` | `shutdown()` | 0 |

A query does not wait for an association. If the link is still joining, it ends with `ERR_LINK` at the next `poll()`. It does not need a set clock, unlike an HTTPS transfer.

## What a query does

1. The first `poll()` starts a lookup through `_zeniba_net`, the non-blocking DNS table that transfers use.
2. Once the name resolves, the service opens a non-blocking UDP socket connected to that address and port. It sends one 48-byte request with NTP version 4 and client mode. The transmit timestamp holds 8 bytes from `os.urandom()` instead of a time, so the request does not reveal the badge's clock.
3. Each later `poll()` reads up to four waiting datagrams, which is the size of the socket's queue. It never waits.

The 5 s deadline starts at `query_time()` and covers the lookup and the reply together. The service sends one datagram and never repeats it. It does not try a second address or server.

`leave()`, `join()`, `shutdown()` and `cancel()` release the lookup and the socket before they return. `zeniba_wifi` calls `leave()` for a reconnect, a trial join, a disconnect and a disable, so each of these ends a running query. A lost link, an exception from the port and the deadline release them in the `poll()` that sees them. If the release itself raises, the service counts it in `stats["close_errors"]` and goes on.

A query does not count as a transfer. It takes none of the two transfer handles, posts no event, and does not appear in `active()` or `live_transfers()`. `poll()` steps the link and all transfers first. `stats["sockets_open"]` and `stats["dns_open"]` include the query. `stats["time_queries"]` and `stats["time_ended"]` count queries and their codes.

### Why 15 seconds between queries

[RFC 4330](https://www.rfc-editor.org/rfc/rfc4330#section-10) forbids SNTP clients a poll interval under 15 s. The pinned lwIP gives a second reason. `_zeniba_net` can forget a lookup, but lwIP keeps asking for up to 7 s per DNS server and 14 s with two, and its table has four entries. A wearer who pressed a button repeatedly on a network without DNS could fill that table and make the lookups of running apps fail. With 15 s between lookups, at most one abandoned entry exists. A query that ended before its lookup started does not count.

## Checks

A datagram that fails one of these checks did not come from the server as an answer to this request. The service counts it in `ignored` and keeps waiting:

- It comes from the server's address and port. lwIP already drops other senders on a connected socket, and the port compares the source again.
- It is exactly 48 bytes long. The request has no extension fields or MAC, so the reply must not have them either.
- Its originate timestamp equals the 8 random bytes of the request.

A datagram that passes them ends the query. If one of the following applies, the code is `ERR_PROTOCOL` with this detail:

| Detail | Name | Reason |
| --- | --- | --- |
| 2 | `TIME_MODE` | Not a server reply (mode 4) |
| 3 | `TIME_VERSION` | Not version 4, the version of the request |
| 4 | `TIME_KISS` | Stratum 0, the kiss of death. The server refuses to serve this client |
| 5 | `TIME_LEAP` | Leap indicator 3, the server's clock is not synchronized |
| 6 | `TIME_STRATUM` | Stratum above 15 |
| 7 | `TIME_ZERO` | The transmit timestamp is zero |
| 8 | `TIME_RANGE` | The time is before 2025-01-01 or after 2099-12-31 UTC |

NTP seconds are 32 bits wide and start again at 0 on 7 February 2036, 06:28:16 UTC. The range from 2025 to 2099 is shorter than one such era, so each wire value matches at most one time in it. The service picks that one. It does not look at the badge's clock to decide, because the clock may be unset. The one wire value that means both "not set" and the first instant of the new era, all zeros, is refused.

## Using the result

For SET09B and any later caller:

1. Start a query only when the wearer asks for it or has opted in. The server sees the badge's address, and the DNS server sees the name.
2. Poll `result()` from the shell's step hook. Do not loop on it, because only the shell's `poll()` moves it.
3. Call `utc()` at the moment the clock is written. Do not store an earlier value. If it returns `None`, the answer is too old and the wearer has to ask again.
4. Show the wearer the time before writing it, and treat it as a claim by the network. TLS uses the clock to decide whether a certificate is valid. A false time can make an expired certificate pass or a valid one fail.
5. If the clock was already set and the answer is far from it, say so instead of replacing it silently.
6. Do not retry in a loop. After `TIME_KISS`, stop using that server. After any other failure, offer the wearer another attempt once `time_wait_ms()` is 0.
7. The result is UTC. The time zone is the caller's concern.

## Port interface

[`zeniba_net_device.Port`](../experiment/network-service/zeniba_net_device.py) has four new methods. Test ports of other tasks do not need them unless they run a query.

| Method | Meaning |
| --- | --- |
| `random(n)` | `n` bytes from `os.urandom()` |
| `udp_open(addr, port)` | A non-blocking UDP socket connected to a numeric address |
| `udp_send(sock, data)` | Bytes sent |
| `udp_recv(sock, n)` | `None` when nothing waits, else `(data, from_server)` |

`close()` also closes UDP sockets. The methods use only the pinned `socket` module. The C module and the vendor patches are unchanged.

## Tests

[`test_network_time.py`](../experiment/network-service/test/test_network_time.py) is part of `network-service-tests`:

```sh
nix build -L .#checks.x86_64-linux.network-service-tests
```

No test contacts a server outside the machine. The packets are synthetic.

- The parser tests cover valid replies, each refused field, wrong lengths, a change in each byte of the cookie, both ends of the accepted range and the seconds around the 2036 rollover.
- The service tests use a scripted port and a manual clock. They cover the request bytes, the age limit of `utc()`, foreign datagrams, a flood, the shared deadline, an exception from every port call, `cancel()`, link loss, `leave()`, `join()` and `shutdown()` in every phase, a trial join during a query, the 15 s interval, refused guest calls and that nothing starts by itself. Two transfers need the same number of polls with and without a flooded query beside them.
- `mpy_time.py` runs the device port under the MicroPython unix port with real UDP sockets on loopback. A reply from another port does not arrive, one with a wrong cookie is ignored, and the valid one is used. One query runs during a real TLS transfer from the [P06 fixture](paced-transfer-fixture.md).

## What still needs a badge

None of this has run on a Tufty 2350. The unix port uses the kernel's UDP sockets, so the calls into modlwip were read in the pinned source and not executed.

- A query to a real time server over CYW43, with the clock unset and set.
- `os.urandom()`, the connected UDP socket and its source address on lwIP.
- `rtt_ms` and `poll_max_us` with power saving on and off.
- A query during two HTTPS transfers, and the memory of the third socket.
- Turning the access point off and starting a Wi-Fi trial join during a query.
- Cancelling during a lookup on a network without DNS, then opening a transfer.
