# Resolver host harness (N23)

`harness.c` runs `firmware/net/resolver.c` over the lwIP 2.2.1 core pinned in `reference/tufty2350/sources.nix`, with [`../../patches/lwip-dns-flush.patch`](../../patches/lwip-dns-flush.patch) applied to a copy. No board is involved. The fakes:

- **Clock.** `sys_now()` returns a counter that only the test advances, starting at `0xfffff000` so retries cross the u32 wrap. Each millisecond runs `sys_check_timeouts()` under the lock.
- **Lock.** The port lock counts its depth. `LWIP_ASSERT_CORE_LOCKED` and the completion signal both require depth 1, and every case ends with depth 0 and no violation.
- **Netif.** It works at the IP layer and queues every packet lwIP sends.
- **DNS server.** The test reads a queued query and injects an answer with a chosen source address, transaction ID and A record, or NXDOMAIN.

`lwipopts.h` keeps the device's DNS settings: mDNS queries on, 4 table entries and requests, 2 servers, 4 retries and all three `LWIP_DNS_SECURE` bits. IPv6 is off.

Each case runs in a forked process, so lwIP's DNS table starts empty.

```sh
nix build --no-link .#checks.x86_64-linux.netnative-resolver-tests
# or locally
nix develop -c bash experiment/netnative/test/resolver/run.sh firmware/net <lwip source> \
  experiment/netnative/patches/lwip-dns-flush.patch <scratch dir>
```

## Cases

| Case | What it proves |
| --- | --- |
| numeric | IPv4 literals, including lwIP's short and hex forms, finish at once without a query or an entry, also with every entry busy. |
| delayed and cached | A query goes to the server, the answer 300 ms later signals the owner once, `take` returns it once. The same name then comes from the lwIP cache, regardless of case and a trailing dot. |
| failure and timeout | NXDOMAIN and a timeout after 4 queries are IO. Without a server the start fails at once. |
| cancelled then late | Cancel frees the entry at once. The later answer signals nothing and counts as late. |
| reused entry | An answer for a cancelled lookup does not complete the next lookup in the same entry. Any other identity field or operation names nothing. |
| full | A fifth lookup is NO_SPACE. Four cancelled lookups still hold lwIP's four requests, so lwIP refuses new names and joins until they end. |
| invalid names and stale epoch | Empty, 254-byte, NUL and operation 0 are INVALID. 253 bytes works. An identity of another interface epoch is STALE, numeric names included. |
| epoch: old cache | After an epoch change the name is asked again and the new answer is returned, not the old network's cached one. |
| epoch: in-flight same name | The old owner gets one signal and CANCELLED. The same name on the new network sends its own query. The old network's answer, from the same server address, and a wrong transaction ID are dropped. |
| epoch: unread answer | An answer that arrived but was not taken is withheld after the change. The same epoch again does nothing. |
| epoch: release | The flush ends in-flight lwIP requests: their callbacks count as late, the source port PCBs are released and four new lookups fit. |
| reset | A new VM frees every entry without a signal. Late answers count. The lwIP cache stays. |
| init | Missing hooks are refused. Without a signal hook lookups still finish. |

The control build links the unpatched lwIP with an empty `dns_flush_all`. Its two epoch cases require the stale results: the old cached address returned at once, and a new lookup that joins the old query and gets the old network's answer. That is the evidence that the patch is needed.

Mutants: 8 in `resolver.c` and 1 in the patched `dns.c`, each caught by the case named in `run.sh`.
