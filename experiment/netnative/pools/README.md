# N55: lwIP pool figures under synthetic load

This experiment compares the stock lwIP pools with a proposed set. It runs on the host, on the pinned lwIP core, and changes no image. Check: `nix build .#checks.x86_64-linux.netnative-pools-tests`.

## Method

`test_pools.c` includes the N40 transfer cases, so two actual verified paced transfers (N40 over N36, N35 and the N30 to N33 stream files) run in the same stack as the synthetic load. The load is made of packet-level TCP peers written in C. They have no lwIP PCB and take nothing from the device heap. They send SYN with an MSS option, data with retransmit and backoff, zero-window probes, FIN and RST, and they ACK with a chosen policy. The device side uses the N54 listener, the N31 receive table, the N32 transmit queue and the N33 close.

Measured with `LWIP_STATS`: peak PCBs, `PBUF_POOL` pbufs, TCP segments and heap use. A copy of `tcp.c` gets four counters (`tcp_kill_prio`, `tcp_kill_timewait`, `tcp_kill_state` for LAST_ACK and CLOSING). The run checks that nothing else in the copy changed. A census of `tcp_active_pcbs` and `tcp_tw_pcbs` gives PCBs by state.

Test pools are the device figure plus 2 PCBs and 2 listeners for the harness HTTPS servers. Unused server slots are parked, so the device limit is exact.

Host layout: heap bytes use `MEM_ALIGNMENT` 8 and are about 2 % off the device. Heap peaks in runs with transfers include up to about 2.4 KB queued by the harness servers, so they are upper bounds.

## Configurations

| Config | `MEMP_NUM_TCP_PCB` | `..._LISTEN` | `MEMP_NUM_TCP_SEG` | `PBUF_POOL_SIZE` | `MEM_SIZE` |
| --- | --- | --- | --- | --- | --- |
| stock | 5 | 8 | 32 | 16 | 8000 |
| proposed | 10 | 4 | 64 | 48 | 8000 |
| heap16 | 10 | 4 | 64 | 48 | 16000 |

MSS 800, `TCP_WND` 6400 and `TCP_SND_BUF` 6400 are the same in all three.

The tested figures are sufficient points, not minima. Only the pool, segment, PCB and heap figures that appear in the tables below were run; where a smaller figure is quoted it is a failing run. The listener count of 4 is not validated: the harness opens 2 application listeners (plus 2 for its own HTTPS servers), so 4 is untested as a minimum and as a limit. In the stock rows, "PCBs 7 of 5" counts the 2 harness server slots the test adds to every configuration; the device figure is 5, and the extra slots are used when the device pool is full and transfers fail to connect.

Static cost of proposed against stock, from the element sizes in the image audit (TCP_PCB 196, TCP_PCB_LISTEN 72, TCP_SEG 16, PBUF_POOL 892 B): PCBs +980, listeners -288, segments +512, pbufs +28,544. Total +29,748 B on the 27,595 B lwIP static total (static lwIP RAM goes from about 27.6 KB to 57.3 KB). The pbuf pool is almost all of it. heap16 adds 8,000 B more. For scale, +29,748 B is about 5.6 % of the 520 KiB of on-chip SRAM of the RP2350, which the stacks, radio buffers and display buffers also use.

## Results

Peaks per scenario on the proposed configuration (stock in brackets where it differs):

| Scenario | PCBs | pool pbufs | segments | heap (host layout) | Result |
| --- | --- | --- | --- | --- | --- |
| two verified transfers | 2 | 5 | 7 | 2360 | both complete, digests match |
| full model: 4 durable, 2 transfers, extra page connection, closing, 2 pending | 10 of 10 (stock 7 of 5, 10 PCB allocation errors) | 42 of 48 (stock 12 of 16) | 46 of 64 | 7336 | all complete; stock fails |
| pool full of live peers | 10 of 10 | 2 | 2 | 1080 | first refusal at the 9th held peer; 10 of 10 streams whole |
| legacy connect, 1 PCB free | 10 | 5 | 5 | 1744 | transfer ok |
| legacy connect, 0 PCBs free | 10 | 1 | 1 | 96 | transfer fails (code 3), 5 PCB errors |
| 100 close cycles | 10 | 6 | 5 | 3944 | 93 TIME_WAIT PCBs recycled (stock 98), durable streams whole |
| control: one lower-priority stream | 10 | 1 | 1 | 96 | `tcp_kill_prio` 1, stream lost |

Active eviction: in every scenario on stock, proposed and heap16, `tcp_kill_prio`, `tcp_kill_state` (LAST_ACK and CLOSING) are 0 for normal-priority streams. `tcp_kill_prio` only kills PCBs with priority strictly below the new one, so it needs a lower-priority stream, as the control shows. TIME_WAIT PCBs are recycled first, as in lwIP `tcp_alloc`. The mutant that removes the `mprio--` step is caught.

### Stalled readers and the #149 limits

#149 sets the receive limit to `TCP_WND` bytes and `2*(TCP_WND/MSS)+8` = 24 pbufs per table. N36 and the `tcp_rx` tests use 1024 bytes and 12 pbufs.

Stalled N40 reader (ring 256, idle 2000 ms, 30,000 B body):

| Receive limit | Callback refusals while stalled | Server retransmits (`nrtx`) | After the reader resumes |
| --- | --- | --- | --- |
| `TCP_WND` / 24 pbufs | 0 | 0 | code 0 after 154 ms; held 6400 B in 9 pbufs |
| 1024 / 12 | 28 | 2 | code 9 (idle expiry) after 2020 ms |

When the receive callback returns `ERR_MEM`, lwIP keeps the refused chain as `refused_data` on the PCB and offers it again on its timers. Later segments for that PCB are dropped while it is held, so the peer retransmits and backs off its RTO. The "refused" counts here are callback refusals (including re-offers). They are not retransmits; retransmits are the separate "server retransmits" column (`nrtx`). In this run the retransmit backoff passed the 2 s idle deadline and the transfer ended with code 9. The limit has to be at least `TCP_WND` for legacy streams, as #149 chose.

Four stalled durable readers plus a healthy fifth peer, limit `TCP_WND` / 24 pbufs:

| Config | Held by stalled streams | Pool errors | Healthy peer |
| --- | --- | --- | --- |
| stock (16 pbufs) | 12,800 B in 16 pbufs | 29 | not served |
| proposed (48 pbufs) | 20,000 B in 25 pbufs (peak 26) | 0 | echoed in 4 ms |

The first chain offered to an empty entry is always kept, so a stream can hold up to max(`stream_max`, `TCP_WND`) bytes. The table limit of 24 pbufs was exceeded (26 held) for that reason. With 1024 / 12 the four streams hold 3200 B in 4 pbufs (peak 6), 84 segments are refused, and each peer gets about 1600 B acknowledged.

### Full model on the 8000 and 16000 B heaps

The same full model, with the 2 transfers, run on the three configurations (heap use in host layout; the harness HTTPS servers share the lwIP heap, so peaks include them):

| Config | Setup peak (joins, page, pending) | Data phase peak | Heap allocation failures |
| --- | --- | --- | --- |
| stock (transfers fail to connect) | 5928 | 7104 | 0 |
| proposed, 8000 | 5928 | 7336 | 12 |
| heap16 | 5928 | 12568 | 0 |

The 12 failures on 8000 occur in the data phase, with the 2 transfers on top of 4 durable echo peers. All streams still complete. Without the transfers the 8000 heap has 0 failures (peak 7104). The setup peak of 5928 B arises with 4 joins, the page connection and 2 pending SYNs, before any data is written (about 900 B per joined durable peer); I did not attribute it between lwIP and the harness.

Capping unacknowledged bytes per durable peer at 1 KiB or 512 B in this model changes nothing (same peaks, same 12 failures). The echo peers ACK promptly, so the cap never binds. The caps help only in the starvation case below, where the far ends do not ACK. So the 1 KiB guidance does not make the full model fit 8000 B. 8000 B is too small for the full model with 2 transfers; heap16 fits it. The test asserts both outcomes.

### Shared heap and peer ACK starvation

Four durable peers whose far end never ACKs, then a healthy peer that sends 1024 B. Each ACK and echo segment needs a heap block, so unacknowledged data starves it.

| Unacked cap per peer | Unacked | Heap in use | Heap allocation failures | Healthy peer (8000 heap) |
| --- | --- | --- | --- | --- |
| whole send buffer (6144) | 6144 B | 7728 / 8000 | 41,991 | not served |
| 2 KiB | 6144 B | 7728 / 8000 | 23,997 | not served |
| 1 KiB | 4096 B | 5952 / 8000 | 0 (peak 7728) | echoed in 3 ms |
| 512 B | 2048 B | 2400 / 8000 | 0 | echoed in 3 ms |

With heap16 the 2 KiB cap is served (9504 / 16000, 0 failures); the whole send buffer still exhausts 16 kB (15,720 B, 41,977 failures).

## Limits and requirements for N56

- Reserve at least one PCB for each legacy transfer; a full pool refuses the transfer (code 3).
- The listener backlog bounds pending PCBs, not accepted peers. N56 must count accepted peers against the 10 PCBs itself.
- The rx table has one `stream_max` for all streams. Legacy streams need at least `TCP_WND`; durable streams want about 1 KiB. N56 needs a per-stream limit or a smaller announced window for durable streams.
- Pbuf demand is the sum of the per-stream retention ceilings plus headroom. Without per-stream limits the proposed 48 pbufs are the cost shown above (+28.5 KB static). A lower pool needs those limits first: in the full model, 24 pbufs with 32 segments gave 162 pool and 5815 segment errors, 32 pbufs with 32 segments gave 35 and 10083, 32 pbufs with 48 segments gave 31 pool errors, and 48 pbufs with 64 segments gave none. One mutant (32 pbufs, 48 segments) is caught by the full model case.
- Bound the unacknowledged transmit bytes across all durable peers, about 1 KiB per peer, for peers that stop ACKing. This guidance holds only for the starvation case on an 8000 B heap, where even then the heap peaked at 7728 of 8000 with nothing else running. It is not a budget for the full model: the legacy transfers and their HTTPS servers share the same heap, and the full model with 2 transfers produced 12 heap failures at 8000 B with or without the cap. Either use 16000 B or measure the transfers' heap share and reserve it first.
- Pool budget: count one retained `refused_data` chain per PCB outside `rx.pool_pbufs`, and headroom for segments in flight (up to `TCP_WND`/MSS = 8 pbufs per stream before the callback sees them). In the full model the table held 24 pbufs while the pool peaked at 42, so 18 pbufs were outside `rx.pool_pbufs`. A budget made only from the table limits will be short.
- All priorities are normal, so no active stream is evicted. Do not give a listener a priority that could kill streams.

Results come from a synthetic host stack, no hardware. Figures vary slightly between runs because the fixtures are regenerated.
