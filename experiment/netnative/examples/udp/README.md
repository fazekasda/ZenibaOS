# UDP multicast echo example (N61)

Image support: none. The managed `socket` and `select` seam (N60) is in no
built image. See [the native reference](../../../../docs/network-native-reference.md#compatibility-matrix).

`main.py` is a ZenibaOS app on the managed `socket` and `select` modules
resolved by the N60 guest seam. `blocking.py` keeps the original blocking
multicast echo loop that this example ports.

## The port

| Blocking (`blocking.py`) | Callback (`main.py`) |
| --- | --- |
| Bind and join in `serve` before the loop | Bind and join in the link-ready callback of `znet.watch` |
| `recvfrom()` blocks | Poll with `select.poll().poll(0)` and read only on `POLLIN`, a bounded batch per callback |
| `sendto()` replies inline forever | Echo each datagram to its sender, unicast or multicast, then return |
| `finally` leaves the group on exit | `close()` drops the membership explicitly before closing; `stop()` does so and unwinds the watch |

`start(ctx)` registers the watch once. The socket is registered with the
poller once; every callback polls once, handles at most four datagrams and
returns promptly. Setup leaves the group (if already joined), closes the
socket it created and re-raises when `setblocking`, `bind`, the join or
poller registration fails. The datagram echo keeps no per-peer state. The
socket state is in `S` so the host check can script datagrams and count joins
and leaves.
