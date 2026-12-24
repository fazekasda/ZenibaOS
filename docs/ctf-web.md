# CTF hotspot and web server

In hotspot mode the badge is everything a player needs. It opens its own Wi-Fi network, serves the page of the [Model Citizens CTF](ctf.md) at `http://192.168.4.1/`, checks the answers, shows the leaderboard and takes a visitor's message for the wearer. There is no other server and no internet access. [`apps/ctf/web.py`](../apps/ctf/web.py) is the part of the [worker](ctf-worker.md) that does this, and [`badge.html`](../apps/ctf/www/badge.html) with [`badge.js`](../apps/ctf/www/badge.js) is the page.

Host tests cover all of this against a stand-in for the radio and the server. No badge and no phone has run it. It needs the image `tufty2350-ctf` with the access point of task CTF12. In every other image `start` answers `radio`.

The [live rounds](ctf-live-rounds.md#worker-and-page-ctf25) have two routes of their own without a cookie, `/ranges/SEED` and `/zones/CODE`, and are played on a laptop. Name resolution for the badge's own names and a captive portal are not here.

## Start

Only `start` in Controls opens the network. The worker then goes through these steps:

1. Claim the radio. This ends a connection to a saved network.
2. Draw a new key and start the network with WPA2 on the channel from the [settings](ctf-settings.md).
3. Look at `znet.info()` until it reports an access point that is up. A call that returned is no proof.
4. Load the five files through the store. They stay in memory, about 62 KB.
5. Listen on port 80.
6. Begin the game, open admissions and answer `start`.

A radio that is busy is asked five times and `info()` ten times, one second apart. If a step fails, the radio goes down again, `why` names the step, and the worker is back in `off`. A start that ends before step 2 has worked leaves the saved network connected.

The key has 12 characters from `abcdefghijkmnpqrstuvwxyz23456789`, which is 60 random bits. There is no `l`, `o`, `0` or `1`, and nothing that a Wi-Fi QR code would have to escape. It is kept in memory only, and the next start draws another one.

## Stop

`stop` closes admissions and the server, turns the radio off, ends the sessions and looks at `znet.info()` until it reports the radio as off, or a saved network if the hotspot never started. That takes up to three seconds. The reply has one field for each part:

```text
{"sessions": True, "listeners": True, "radio": True}
{"sessions": True, "listeners": True, "radio": False, "why": "the radio did not go down"}
```

A field is `True` only if that was seen. The worker exits after either reply, and the firmware then takes down what is left. That happens after the reply, so nobody has checked it. If the reply says that the radio did not go down, switch the badge off.

If the network ends during a game, the worker closes admissions, takes down the server and the radio, and reports `the hotspot went down`. It starts nothing again. After a crash, a restart or a stop the network stays down, too.

## Requests

Everything is plain HTTP. The key of the network protects it from outsiders, but other players in the network are not kept from listening.

Bounds:

| What | Limit |
| --- | --- |
| Requests at once | 5, and 4 phones in the network. Up to 4 more connections [wait](ctf-network.md#clients-that-wait), 20 seconds at most |
| Body | 256 bytes, and 1,024 for a [message](#messages) |
| Time for the body, and then to act on it | 5 seconds each |
| Time for the store to save an award or a message | 10 seconds, then `busy` |
| Time to take a reply | 30 seconds |
| A request that the worker never answers | 45 seconds, then the firmware closes it ([answer deadline](ctf-network.md#the-answer-deadline)) |

A request that is over a limit gets no reply, and the connection is closed. Only a slow store is answered. If the store has said nothing by its time, the reply is `busy`. An answer that it has given by then and that is not sent yet still goes out, with 5 more seconds. A request for which there is no place or no memory is closed, and the places of clients that have gone are freed first. Each connection carries one request.

- `Host` has to be `192.168.4.1` or `192.168.4.1:80`, on every route. This refuses a foreign name that points at the badge.
- A `POST` needs `Origin: http://192.168.4.1`. This refuses the page of another site, and a browser that sends no `Origin`. Firefox sends it since version 70.
- The path has to match a route exactly. No part of a request ever becomes the name of a file, and no route reaches an admin verb.

### Session

A session belongs to a random 128-bit token, sent as the cookie `ctf` with 32 lowercase hex digits. The client draws the token and sends it with `join`. The badge binds it to the session. A `join` that is repeated with the same token gets the same session, so a lost reply costs nothing. The page also sends `n`, a random text of one try to join. After the wearer has ended that session, a copy of the same try that arrives late is refused with `ended` and gives no new session; the next press of Join sends another `n`. The badge remembers the last eight.

The page sets the cookie itself, with `SameSite=Strict`, for one day. It keeps a token that the browser has, so a second tab or a second try joins the same session. A cookie without a time could go away when a phone closes the browser, and the nickname would be `taken` until the wearer ends the old session. **It is not `HttpOnly`**, because the firmware's HTTP server can set no header but the type and length. Any script on the page could read it. The page therefore has a Content-Security-Policy that allows only the badge's own files, in a meta tag for the same reason, and it shows every name as text.

A token is worthless once its session has ended. The nickname alone never takes over a session.

### Routes

| Request | Reply |
| --- | --- |
| `GET /`, `/style.css`, `/rounds.js`, `/badge.js`, `/page.js` | The file. Only the path is looked at. |
| `GET /api/board` | The leaderboard and whether messages are open, without a session |
| `GET /api/me` | The session's player and rounds |
| `GET` and `HEAD /ranges/SEED`, `GET /zones/CODE` | The [live rounds](ctf-live-rounds.md), without a cookie |
| `POST /api/join` | The same, for a new session |
| `POST /api/answer` | Whether the answer is right, after the award is on flash |
| `POST /api/message` | That the [message](#messages) is on flash, without a session |

No route reads, lists, counts or deletes messages, and no reply says how many there are.

A refused request has `{"err": code}`. What the game refuses has the status 200, with the [codes of the service](ctf-interfaces.md#the-service-ctf):

| Status | `err` | Meaning |
| --- | --- | --- |
| 200 | `sid` | No session, or no complete token |
| 200 | `nick`, `taken`, `full`, `state` | `join`: a nickname that is not allowed or in use, no place left, admissions closed |
| 200 | `ended` | `join`: a late copy of a try whose session was ended on the badge |
| 200 | `args` | `answer`: the seed is not this session's, or the answer has the wrong form |
| 200 | `off` | `answer`: this challenge is not selected or not a phone round |
| 200 | `wait` | Three wrong answers. `ms` says how long to wait. |
| 200 | `busy` | Nothing is decided yet. Send the same request again after a second. |
| 200 | `store` | Not saved. Send it again. |
| 200 | `full` | `answer`: no room for more awards. `message`: the mailbox is full. |
| 200 | `args` | `message`: a field is missing or no text, the text is too long, blank or has a control character, or `sub` is not 16 hex digits |
| 200 | `state` | `message`: messages are paused |
| 200 | `off` | `message`: this image has no mailbox |
| 400 | `args` | The body is no JSON object, or a text is not UTF-8 |
| 403 | `denied` | Wrong `Host` or `Origin` |
| 404 | `unknown` | No such route |
| 405 | `args` | Wrong method |

### Samples

These replies are from the worker on the host. Any HTTP client in the badge's network can send the requests:

```sh
B=http://192.168.4.1
T=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
curl $B/
curl $B/api/board
curl -b ctf=$T -H "Origin: $B" -d '{"nick": "Ada"}' $B/api/join
curl -b ctf=$T $B/api/me
curl -b ctf=$T -H "Origin: $B" -d '{"id": "lease", "seed": "d46b2c28", "answer": [7, 2, 3, 0]}' $B/api/answer
```

`GET /` returns `badge.html` as `text/html; charset=utf-8`. The other files are the same with their own types.

`GET /api/board` has the rank, nickname and points of every player with points, `open` for the admissions and `messages` for whether the wearer takes them:

```json
{"season": "hamburg-1", "open": true, "rows": [[1, "Ada", 10]], "messages": true}
```

`POST /api/join` and `GET /api/me` have the ID, points, whether it is solved, and seed of each selected round that can be played, the [live rounds](ctf-live-rounds.md) included:

```json
{"nick": "Ada", "points": 0, "ch": [["lease", 10, false, "d46b2c28"], ["cache", 10, false, "b22a1040"], ["route", 10, false, "652f86e1"], ["relay", 30, false, "5c0e9a44"], ["ranges", 30, false, "9d31f7b0"], ["zones", 30, false, "1a44c2de"]]}
```

Without a session `GET /api/me` is `{"err": "sid"}`.

`POST /api/answer` takes the seed from the list and the answer in the form that [`rounds.solve(id, facts)`](ctf-rounds.md#python-interface) returns:

```json
{"ok": true, "new": true, "points": 10, "flag": "CTF{four_messages_one_xid}"}
```

Sent again, it has `new` false and adds nothing. A wrong answer is `{"ok": false, "new": false, "points": 10}`, and the fourth try after three wrong ones is `{"err": "wait", "ms": 29994}`.

A test client can solve every round with [`apps/ctf/rounds.py`](../apps/ctf/rounds.py):

```python
facts = rounds.make("lease", int(seed, 16))
answer = rounds.solve("lease", facts)
```

## Messages

A visitor leaves the wearer a note, a contact or both. No session, nickname or place is needed, and it works while admissions are closed and both places are taken. The request has three texts:

```sh
curl -H "Origin: $B" -d '{"note": "Hello", "contact": "", "sub": "3f9c0a7d51e24b86"}' $B/api/message
```

The reply is `{"ok": true}` once the message is on flash. `sub` is 16 hex digits that the client draws once for each message. A repeat with the same `sub` is `{"ok": true}` too and stores nothing, also while messages are paused or the mailbox is full ([mailbox](ctf-mailbox.md#the-workers-side)). So a client that lost a reply sends the same request again.

The handler turns CR LF and a lone CR in the note into LF. Then it allows 280 bytes of note and 120 of contact in UTF-8. The store refuses the rest: a control character other than the line feed in a note, a text that is blank or no valid Unicode, and a malformed `sub`.

The wearer opens and pauses messages with `acceptMessages` in the [settings](ctf-settings.md) and with **Messages** in [Controls](ctf-controls.md). The worker passes both on to the store, which decides.

The message is a job of the worker like an award. There is at most one at a time, and another one is `busy` meanwhile, so a burst of messages puts at most one job ahead of an award. Nothing logs a message, and none is in a score, an event or an error. The worker drops its copy when the store has taken the text. The request's body is dropped before that.

After a new message is stored, the next ones are `busy` for 5 seconds, also a repeat of a stored one. The page sends again after 2 and 4 seconds, so a visitor who comes right after another one sees the message delivered without doing anything. The pause keeps a script from filling the 50 places in seconds. A patient script can still fill them, in about 4 minutes. The wearer answers that by pausing **Messages** in Controls and deleting in the inbox.

### The size of a body

The page sends `{"note":"…","contact":"…","sub":"…"}`, which is 49 bytes around the two texts. JSON writes a quote, a backslash and a line feed as two bytes each, and the page replaces every other control character by a space. So the longest valid message of the page is 49 + 2 × 280 + 2 × 120 = 849 bytes. The route reads up to 1,024. A client that writes every character as `\u` and four digits needs more and gets no reply. The other routes keep 256.

The firmware's HTTP server takes up to 64 KiB and holds 2 KiB of each body until the app reads it ([networking](ctf-network.md)). The limit here is the worker's own. A body's buffer is made for its route and dropped once the request is acted on. Five messages at once need 5,125 bytes of buffers, against 1,285 for the other routes. Acting on one needs a copy or two of its body for a moment, one request at a time, and one message job holds up to 400 bytes of text. For valid messages all of this is less than 10 KiB. A hostile body costs more while `json` reads it: 1,024 opening brackets took 74 KB on the 64-bit test port, and about half of that is expected with the badge's words. It is free again at once, and the shared heap has 8 MB.

## The page

`badge.html` loads the same [rounds](ctf-page.md) as the static site and adds `badge.js`:

- the notice that nickname and points are public, with the advice to take a pseudonym
- the nickname, the player's rounds (all six if selected) and points, and the leaderboard, which needs no session
- the right answer goes to the badge by itself, and the page says that it is saved only after the badge has said so
- a note that this network has no internet
- **Leave a message**, after the leaderboard, for players and visitors: a text field, an optional contact, a count of the UTF-8 bytes of each and a send button. It says before sending that the wearer keeps the message on the badge until they delete it, that it is stored as plain text, that the hotspot is shared, that the contact is optional and that no reply comes through the page. While messages are paused one line says so instead. The page learns that from the leaderboard, so **Refresh the leaderboard** updates it.
- after a request without a reply, a new try after 2, 4 and then every 8 seconds, with a line that says so. After six tries the page stops and offers **Try again**. Each kind of request has one such series, and it ends when the player leaves the view.

The page draws the `sub` of a message and keeps it until the badge says that it has the message. Then it empties the form. If the text is changed before that, it is another message with another `sub`. What is typed stays when the view changes, and a reload forgets it.

After a reload the cookie brings the session back. The page stores nothing else and asks only the badge. For a phone round that is not the phone's own, the page says that it gets no points and asks the player to join and open the round from their list. It shows no code, since the badge takes none in hotspot mode.

A practice round exists in this copy only as an address, for example `http://192.168.4.1/#lease.0000000b`. In a hotspot game Citizen shows no round, so a phone gets its rounds from its own list on the page.

## Tests

- [`test_web.py`](../tests/ctf/test_web.py) runs the worker under the real shell with the real store and [`fake_znet.py`](../tests/ctf/fake_znet.py), in the check `ctf-worker-tests`. It covers two players and a visitor, a third player, repeated and lost replies, an abandoned request next to its retry, slow and oversized requests, foreign and stale cookies, wrong `Host` and `Origin`, a store that fails, a radio that refuses or does not come up, the loss of the network, and Stop in every state, also with a radio that does not go down. For messages it covers each refusal, repeats and lost replies, the largest body, five at once with an award between them, and that nothing prints a text.
- [`test_badge_page.py`](../tests/ctf/test_badge_page.py) plays the page in Chromium, in the check `ctf-page-tests`. [`badge_site.py`](../tests/ctf/badge_site.py) serves it with the worker's own code. Run alone, that file serves the page for a look by hand.

## What needs a badge and real phones

- Whether the network comes up, how long that takes, and whether `info()` tells the truth about the radio. An independent receiver has to confirm that Stop ends the transmission.
- Joining and playing with iPhones and Android phones, which may leave a network without internet or ask about it. Some send requests of the page over mobile data meanwhile.
- Two phones that load the page at once, with five connections for both
- The load time of the page, and the free memory with the five files in it
- Awards on flash while phones load the page
- The message form with a phone's keyboard, and the count of bytes for emoji
- How long an append of a message stops core 1, and the free memory with five messages at once
- The strength of the signal at the edge of the range, with replies that break off
