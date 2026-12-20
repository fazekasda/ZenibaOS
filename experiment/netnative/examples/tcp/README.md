# TCP echo example (N61)

Image support: none. The managed `socket` and `select` seam (N60) is in no
built image. See [the native reference](../../../../docs/network-native-reference.md#compatibility-matrix).

`main.py` is a ZenibaOS app on the managed `socket` and `select` modules
resolved by the N60 guest seam. `blocking.py` keeps the original blocking
loop that this example ports.

## The port

| Blocking (`blocking.py`) | Callback (`main.py`) |
| --- | --- |
| Bind and listen before the loop | Bind and listen in the link-ready callback of `znet.watch` |
| `accept()` blocks until a client arrives | Poll with `select.poll().poll(0)` and accept only when the listener reports `POLLIN` |
| `recv()` blocks | Read a bounded batch per client, register `POLLIN` once |
| `sendall()` retries until everything is gone | `send()` once per writable notification, keep the unsent tail and register `POLLOUT` while it is non-empty |
| EOF closes the connection immediately | Mark EOF, flush the tail first, then close; a reset or error closes at once |
| A stalled peer had no timeout | Each client has an idle deadline (`IDLE_MS`); a client with no send progress for that long is closed from the normal callback check |

`start(ctx)` registers the watch once. Every callback takes a bounded batch,
returns at once and never loops on `EAGAIN`. Setup and accept close the socket
they created and re-raise when `setblocking`, `bind`, `listen` or poller
registration fails. The per-client deadline is measured with wrap-safe
`time.ticks_diff(time.ticks_ms(), client["seen"])`; successful `send` bytes
refresh it. `teardown()` closes the listener and every client when the link
leaves the up phase; `stop()` does the same and unwinds the watch. The socket
state is in `S` so the host check can script peers and inspect masks.
