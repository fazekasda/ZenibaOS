# CTF live rounds

The three expert rounds of the [design](ctf.md#six-rounds-to-prototype) talk to the badge itself. This page fixes what their parts agree on, so that the firmware, the rules and the worker can be built and reviewed separately. A task that needs a different interface changes this page in the same pull request. Nothing here has run on a badge.

| Round | ID | The player talks to | Lesson |
| --- | --- | --- | --- |
| Partial Delivery | `ranges` | `http://192.168.4.1/ranges/SEED` | Ranges, ETags and starting again when the edition changes |
| Relay Desk | `relay` | UDP port 4210 | Sequence numbers, duplicates, reordering and asking again |
| Split Jurisdiction | `zones` | DNS on UDP ports 5300 and 5301, then one HTTP request | Referrals, aliases and service records |

They need a laptop, or a phone with a terminal. They run in hotspot mode only. `SEED` is the round's seed as 8 lowercase hex digits. It names the player's session, because no two running sessions have the same seed for a round. It is public.

## Common rules

- **An answer cannot be worked out from this repository.** The worker draws 16 random bytes for each session, the secret. It never leaves the badge. The contents of a round follow from the secret, the ID and the seed. The generator has 32 bits of state, so someone with this code could search for a skipped step from what they see; this is accepted because it is more work than the round.
- **Every round ends with a text answer.** The player enters it on the badge's page. The page sends it to `POST /api/answer` with the seed, as for a phone round, and `answer` is a string. So the session, the three tries before a wait, the award and the flag are those of the phone rounds.
- An answer is compared without spaces and without regard to case.
- Nobody joins over UDP. The relay gives no reply to a datagram with the seed of no running session. The name servers answer `NXDOMAIN` for it, as the table of [Split Jurisdiction](#split-jurisdiction) says.
- A reply goes only to the address that asked. One datagram brings one reply of at most 512 bytes, except `HELLO` of the relay, whose stream is bounded below.
- Every end of the hotspot ends the ports and the rounds with it.

## Firmware

Both parts are in `tufty2350-ctf`. V1 and `tufty2350-netnative` stay byte-identical.

### Response headers (CTF15)

`Request.reply(status, body, content_type=None, length=None, keep_alive=False, headers=())`

`headers` is a tuple or list of `(name, value)` pairs of `str`, at most 8 pairs, each pair a tuple or list. The names and values together are at most 512 bytes; the `: ` and the line ends do not count. Each name is at most 64 bytes and each value at most 256. A value is visible ASCII with spaces or tabs inside only, and may be empty. More pairs, more bytes or a longer name or value raise `ValueError`, and a wrong type raises `TypeError`. The names that [`reply.rs`](../firmware/src/net/http/reply.rs) reserves, a name that is no token and a value with a control character raise `ValueError`, and nothing is sent. The request can then still be answered. Without `headers` the bytes on the wire are those of before.

A reply to `HEAD` with a `length` sends no body, and the server does not know when the head has gone out. Call `reply(200, length=N, headers=...)`, keep the `Request` referenced and call `write(b"")` at each turn until it raises `OSError(EBADF)`. That means done. If the request is closed or dropped earlier, the client gets nothing. A 304, and a `HEAD` reply without a `length`, can be dropped at once.

### Datagrams (CTF16)

| Call | Result |
| --- | --- |
| `znet.udp_listen(port)` | An `Endpoint` on the access point's address. Only the holder of the radio claim, while the access point is up, or `OSError(EPERM)` or `OSError(ENODEV)`. `OSError(EADDRINUSE)` for a port in use, `OSError(ENOMEM)` with no free place, `ValueError` for a port outside of 1024 to 65535. `OSError(EIO)` if the badge could not do it now, see below. At most 3 at once. |
| `Endpoint.recvfrom()` | `(data, (address, port))` with `bytes`, `str` and `int`, or `None` if nothing waits. A datagram of more than 512 bytes is dropped and never cut. |
| `Endpoint.sendto(data, to)` | `True` if the badge took it for sending, `False` if there is no room now. At most 512 bytes, or `ValueError`. `to` is `(address, port)` with an address inside the access point's network, not the badge's own, and a port of 1 to 65535, or `OSError(EINVAL)`. No broadcast and no multicast. |
| `Endpoint.port`, `Endpoint.closed`, `Endpoint.close()` | A second `close()` does nothing. |

A datagram that arrives signals the owner's `znet.watch()`, and so does a `recvfrom()` that leaves one waiting. `znet.events()` can then be empty. Each endpoint keeps two datagrams and drops the next ones.

`sendto()` cannot wait for core 0, so the badge queues up to four datagrams for all endpoints and sends them in its next step. An address that answers no ARP request within 500 ms gets nothing. [ctf-radio.md](ctf-radio.md#udp-endpoints) has the details.

An endpoint ends with its instance however that ends, with the access point, on sleep, USB disk mode and soft reset. After that `recvfrom()`, `sendto()` and `port` raise `OSError(EBADF)`, and `closed` is true. The same holds after `close()`. Calls come from core 1. lwIP runs on core 0 only.

`udp_listen()` raises `OSError(EIO)` when core 0 does not take the call within 200 ms, for example while it writes flash, when the network service stops during the call, or when lwIP refuses the address. Nothing is left behind. On this `EIO` the round stays closed and the worker tries again at its next ticks, at most as often as a start of the hotspot is retried. After that, and for any other error, the start ends as it does when the web server fails.

`True` from `sendto()` is not a delivery. `close()` sends what was queued before it, in the next step of core 0. A datagram that then still waits for an ARP answer or for memory is dropped. So is one that lwIP has no memory for during 500 ms.

The attribute `znet.udp_listen` tells the worker that the image has the live rounds. Both firmware parts are in the image or neither is.

## Rules (CTF17)

`apps/ctf/ranges.py`, `apps/ctf/relay.py` and `apps/ctf/zones.py` are pure: no firmware module, no clock, no randomness of their own. Each has `HINT` and `LESSON`, at most 240 characters of ASCII, and one class. They import the generator from `rounds.py`.

The stream of a round is that of [the generator](ctf-interfaces.md#the-generator) with the ID `id + "." + secret as 32 hex digits`.

| Class | Calls |
| --- | --- |
| All | `check(text)` returns a `bool` and never raises for a `str` |
| `ranges.Round(seed, secret)` | `reply(method, headers)` returns `(status, body, content_type, headers)`. `headers` in is a callable that takes a lowercase name and returns a `str` or `None`. |
| `relay.Round(seed, secret)` | `stream()` returns the list of datagrams of one stream, in the order of sending. `part(n)` returns the reply to `AGAIN` for part n (the part or `SENT n`), or `None` for a number outside of 1 to 12. |
| `zones.Round(seed, secret)` | `name` is the first question. `page(code)` returns the text for `/zones/CODE`, or `None` if the code is not of this round. |

`relay.parse(data)` returns `("hello", seed)`, `("again", seed, n)` or `None`. `zones.answer(server, data, find)` returns the reply to one DNS message as `bytes`, or `None` for no reply. `server` is 0 for port 5300 and 1 for port 5301. `find(seed)` returns the `Round` of a running session, or `None`.

### Partial Delivery

The manifest is ASCII text of 16 lines and 3,000 to 3,800 bytes. Each line names a parcel's step and ends with a mark, one letter or digit of `A`-`Z` and `2`-`7`. The answer is the 16 marks in the order of the lines. The first lines say so in words.

There are two editions of the same length. No line has the same mark in both, so a manifest that mixes them has a wrong answer. The badge changes to the second edition after 2 to 4 partial replies (206), which is always before a first delivery is complete. It stays there. So the answer is that of the second edition.

| Request | Reply |
| --- | --- |
| `HEAD` | 200 with `ETag`, `Accept-Ranges: bytes` and the length of the manifest. `Range` is ignored. |
| Another method | 405 with `Allow: GET, HEAD` |
| `GET` with one range | 206 with `Content-Range` and `ETag`, and at most 512 bytes. A longer range gets its first 512, and `Content-Range` says so. |
| `GET` without a range | 400 and a text that this desk hands out parts of at most 512 bytes |
| More than one range, or another unit | 400 and a text |
| A range behind the end | 416 with `Content-Range: bytes */SIZE` |
| `If-Match` that names no current ETag | 412 with the current `ETag`. `*` matches. |
| `If-Range` that is not the current ETag | As without a range, which is what RFC 9110 asks for |
| `If-None-Match` that names the current ETag, weak or strong | 304. RFC 9110 asks for it. |

Every reply has the current `ETag`, a strong one, and `Cache-Control: no-store`. `HEAD` and refused requests do not count as partial replies. A request that gets 400 or 405 has its conditions ignored (RFC 9110 13.2.1); otherwise `If-Match` comes before `If-None-Match` and both before the 416. A `Range` of more than 100 characters is refused with 400.

For `HEAD`, `Round.reply` returns the whole manifest as the body, because its four results have no other place for the length. The caller declares that length and sends no byte of it.

### Relay Desk

Datagrams are ASCII. A line feed at the end of the player's datagram is allowed, with or without a carriage return before it. The badge ends each of its datagrams with a line feed, so that `nc` shows them on lines of their own. `parse` returns the seed and n as integers; n has 1 or 2 digits and `part` refuses one outside of 1 to 12.

| The player sends | The badge sends |
| --- | --- |
| `HELLO SEED` | The stream |
| `AGAIN SEED n` | Part n if the stream leaves it out, else `SENT n` |

The dispatch has 12 parts of 3 letters or digits. A part is `n/12 XYZ`, with n from 1. The answer is the 12 texts in order, 36 characters.

A stream has 14 datagrams, 40 ms apart: 11 parts, two of them twice, and `END 12` last. One part from 2 to 11 is never in it. No part stands more than 3 places from where it would be without the reordering, and at least two are out of order. Every `HELLO` brings the same stream, so a player can repeat it after a real loss. `AGAIN` gives the text only of the part that the stream leaves out. For any other part from 1 to 12 the reply is `SENT n`: it is in the stream, and `HELLO` brings the stream again. So `AGAIN` alone cannot collect the dispatch, and a real loss is repaired with another `HELLO`.

A `HELLO` during a stream or within one second after its end gets no reply. One session gets at most 10 parts a second for `AGAIN`.

### Split Jurisdiction

The badge plays two DNS servers. Every name is under `.example`. The server on port 5300 has the zone `example`. The one on port 5301 has the zone `SEED.example`. `WORD` and the codes come from the secret. `WORD` is 8 characters of `a`-`z` and `2`-`7`, one of 32^8 (about 10^12), so that nobody gets past port 5301 by trying every word.

1. The page shows the first question: ask `192.168.4.1`, port 5300, for the `SRV` record of `_parcel._tcp.SEED.example`.
2. Port 5300 refers to the zone's own server: `NS` in the authority section, and as additional records its `A` (`192.168.4.1`) and a `TXT` record `port=5301`, because an `NS` record has no port.
3. Port 5301 answers with a `CNAME` to `_parcel._tcp.WORD-SEED.example`. That is outside of its zone, so the rest of the chain is not in the reply.
4. Port 5300 answers that name with two `SRV` records of different priority, both with port 80. Their order in the reply follows from the secret.
5. The `TXT` record of each target has a path, `path=/zones/CODE`. The target with the lower number gives the receipt of 8 characters, which is the answer. The other one says that it is the desk to try second.

A standard DNS client can take every step. Replies are at most 512 bytes and never truncated. The question is repeated with the spelling it came with. Names compare without regard to case. An EDNS record in the question is ignored.

| Question | Reply |
| --- | --- |
| Not under `.example`, or another class than `IN` | `REFUSED` |
| On port 5301, a name outside of every `SEED.example` | `REFUSED`: the server is not responsible for it, and `NXDOMAIN` would claim that it does not exist |
| A name with the seed of no running session | `NXDOMAIN` with the `SOA` of `example`. No round is needed for it. |
| Another name that does not exist | `NXDOMAIN` with `SOA` |
| A name that exists, with a type it does not have | No answer, `SOA` in the authority section. So is `DS` for `SEED.example` on port 5300, which the parent answers itself. |
| Another opcode | `NOTIMP` |
| A message with a header that cannot be read further, or not exactly one question | `FORMERR` |
| Less than 12 bytes, or a message that is a reply | Nothing |

## Worker and page (CTF25)

- The rounds of a session are made at the first request that needs them and dropped with the session. The secret belongs to the session.
- The worker opens the three ports as the last step of the start, after the web server. A port that cannot be opened ends the start as a failed web server does, after the retries for `EIO` that [Datagrams](#datagrams-ctf16) describes.
- One callback of the worker handles at most 4 datagrams and then lets the web server go on.
- The three rounds are playable when the mode is `hotspot` and the image has `znet.udp_listen`. Otherwise they are listed as not available, as before.
- `GET /api/me` lists them with their seed like the phone rounds. The page shows the task, the address, one example command for macOS, Linux and Windows, the hint, a field for the answer and, after the award, the lesson. The page's texts and those of the modules are the same, and a test compares them.
- The IPC calls `round` and `text` work for them. `cards`, `picks`, `code` and `pick` answer `off`. Citizen shows that the round is played on a laptop, with the address of the page. In a hotspot game it has no list of rounds, so `hello` has `live: True` while the hotspot is up and a selected challenge is a live round that can be played, and Citizen then shows **Expert rounds** in its menu.
- `GET` and `HEAD` for `/ranges/SEED` and `GET` for `/zones/CODE` need no cookie. The `Host` check is that of the other routes. A seed or a code of no running session is 404 `unknown`, and so is every path of the two routes when the live rounds are not available.
- A wrong text answer counts as a wrong try. An `answer` that is no string is `args` and counts none.

### Bounds in the worker

[`live.py`](../apps/ctf/live.py) keeps, for each of the two sessions at most, one secret, three rounds, one stream and the times of the last 10 replies to `AGAIN`, and for all together at most 4 replies that `sendto()` had no room for. Each of these, and a datagram of a stream that was refused, is tried again for 1 second and then given up. The rest of a stream is then given up too, and the next `HELLO` brings it again. A datagram that arrives when the worker has no memory is lost, as UDP allows. A look at idle ports and streams, at the replies that wait and at a round that is made needs no memory.

`udp_listen()` that raises `EIO` is tried 5 times, one second apart, like a step of the start of the hotspot.
