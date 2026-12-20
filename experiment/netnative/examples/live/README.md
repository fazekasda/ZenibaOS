# Live WebSocket example (N73)

Image support: the netnative candidate image has no HTTP server or WebSocket. The full
feature image links both, but it is not promotable and the example was not run
on it. See [the native reference](../../../../docs/network-native-reference.md#compatibility-matrix).

`main.py` serves a small self-contained page on `http://<host>:8080/` and
upgrades same-origin `GET /ws` requests to WebSocket connections. The page
uses inline JavaScript and a `ws://` URL, with no external CDN, font or
credentials.

## Run

Copy `main.py` into a ZenibaOS app folder and start it from the launcher with
the network up. The app listens on port 8080 and answers these routes:

- `GET /`: the page. It opens `ws://<host>:8080/ws`, reconnects after a close,
  shows the live tick count, and has buttons that send a text and an 8-byte
  binary message. Echoes are appended to the page log.
- `GET /ws`: upgrades after checking the route, Host-derived Origin and the
  four-durable-peer limit. A fifth concurrent WebSocket gets HTTP 503 with
  `Connection: close`; existing peers are not evicted.
- Anything else: HTTP 404 (405 for a non-GET on `/` or `/ws`).

The periodic `tick N` text is sent to every connected peer every second.
Messages that the bounded one-message WebSocket output refuses with `EAGAIN`
are kept in a per-peer pending queue and sent in order on `WRITABLE`, so a
slow reader does not lose, duplicate or reorder its echoes and does not block
the other peers. A peer that stops draining is closed by the native WebSocket
stall deadline. Link loss and `stop()` close the listener and every peer and
cancel the timer.

The host check `netnative-live-example-tests` drives the app through scripted
HTTP/1.1 and RFC 6455 peers (`test/native/live`). It does not exercise a real
phone browser or radio hardware.

## Security note

An open AP and plain HTTP/WS give no authentication or confidentiality. Serve
public demo data only. The Origin check stops a browser on another page from
opening `/ws` against the badge, but it is not a user authentication check.

## Limits

At most four durable WebSocket peers plus the server's short-lived transient
HTTP slot. Inbound and outbound WebSocket messages are limited to 2,048 bytes
by the N72 binding. The example keeps at most 32 pending messages and 8,192
app-queued bytes per peer; exceeding that on an echo closes that peer.
