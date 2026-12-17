# Raw lwIP host harness (N07)

`harness.c` runs the unmodified lwIP 2.2.1 core, pinned in `reference/tufty2350/sources.nix`, on the build host. No board is involved. It links three fakes:

- **Clock.** `sys_now()` returns a counter that only the test advances, one millisecond per step, with `sys_check_timeouts()` at each step. It starts at `0xfffff000`, so the timer cases cross the u32 wrap.
- **Netif.** The interface works at the IP layer. Output copies each packet into a 32-slot queue. A case can make output return an error, take the link or the interface down, or let the queue fill. Input allocates a pool pbuf and calls `ip4_input`, as a driver does.
- **Allocator.** `mem_malloc`, `mem_free`, `memp_malloc` and `memp_free` are wrapped with `-Wl,--wrap`. The real lwIP heap and pools stay in use. The wrapper fails chosen attempts and counts live blocks, and every case ends with a leak check.

Run it with `nix build --no-link .#checks.x86_64-linux.netnative-lwip-tests`, or locally:

```sh
nix develop -c bash experiment/netnative/test/lwip/run.sh <lwip source> <scratch dir>
```

`run.sh` builds the harness twice, with AddressSanitizer and UndefinedBehaviorSanitizer and plain at `-O2`, and runs both. It then builds four mutants, each breaking one fake, and requires the named case to catch each one.

## Cases

| Case | What it proves |
| --- | --- |
| udp delivery in and out | A datagram built by the test (its own checksum code, not lwIP's) reaches the bound PCB. A zero-length one does too. A reply leaves with correct addresses, ports, length and checksums. |
| udp rejects | A bad UDP checksum, a bad IP header checksum and a 19-byte packet are dropped. A closed port sends one ICMP port unreachable. |
| timer expiry | `sys_timeout` fires on the exact millisecond and not one before, across the wrap, in registration order for equal deadlines. `sys_untimeout` cancels. Timeout entries return to the pool. |
| SYN retransmit | With every frame lost, the SYN goes out at +0, +2,750, +5,750 and +8,750 ms, and a second run gives the same times. |
| allocation failures | A failed receive pbuf drops the frame. A failed send pbuf returns `ERR_MEM`. `udp_new` and `tcp_new` return NULL when their pool refuses. The next attempt works. |
| pool exhaustion | The UDP PCB pool runs out at `MEMP_NUM_UDP_PCB` (5) and recovers. |
| netif failures | A driver error comes back as `ERR_IF`. A down link or interface gives `ERR_RTE` and receives nothing. A full queue drops frames silently. |
| tcp delivery | The stack connects to itself through the netif, sends 3,000 bytes in 800-byte segments, closes, and leaks nothing after TIME_WAIT. |
| tcp allocation sweep | Each of the 36 allocations of that exchange is failed once in turn. Every run delivers all bytes after lwIP retransmits (33) or fails with an error and a correct prefix (3). None leaks or trips a sanitizer. |

## Findings for later rows

- lwIP 2.2.1 resends a SYN on a fixed 3 s RTO with no backoff (`tcp_slowtmr` skips backoff in `SYN_SENT`). The first resend comes 250 ms early because the slow timer runs on every other 250 ms `tcp_tmr` call. N30 connect timeouts should expect this.
- When `tcp_new` finds the PCB pool empty, lwIP kills a TIME_WAIT or lower-priority PCB and retries. A single refused allocation is therefore not enough to make `tcp_new` fail.
- When lwIP cannot re-arm a cyclic timer, `sys_timeout` asserts. Without assertions the timer stops for good. The harness never fails `MEMP_SYS_TIMEOUT`. The device pool must have headroom, and N55 should record its peak.

## Differences from the device configuration

`include/lwipopts.h` copies the heap, TCP and pool numbers of the pinned MicroPython configuration (`MEM_SIZE` 8,000, `TCP_MSS` 800, 32 TCP segments, 5 UDP PCBs, listen backlog). It leaves out Ethernet, ARP, IPv6, DHCP, DNS, IGMP and mDNS, which no case here uses. `MEM_ALIGNMENT` is 8 because the host is 64-bit; the device uses 4.
