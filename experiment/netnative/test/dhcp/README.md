# AP-only DHCP server host harness (N50)

[`patches/n50-ap-dhcp-server.patch`](../../patches/n50-ap-dhcp-server.patch) changes the stock netutils DHCP server, `shared/netutils/dhcpserver.c` and `.h` of the pinned MicroPython (`micropython` in `reference/tufty2350/sources.nix`). The CYW43 driver starts that server from `cyw43_cb_tcpip_init` on the AP interface when `CYW43_NETUTILS` is set, and stops it from `cyw43_cb_tcpip_deinit`. The patch edits the file in place and keeps `dhcp_server_init` and `dhcp_server_deinit` as they were, so there is still one server and the driver needs no change. Only the CTF images apply it (CTF12), with the driver's own start and stop taken out.

What the patch changes:

- **AP only.** The PCB binds port 67 on the netif that has the server address, through `udp_bind_netif`. A request that arrives on the station netif, broadcast or unicast to 192.168.4.1, gets no answer.
- **Checked bind.** `dhcp_server_status()` returns 0 while serving, `-MP_EADDRINUSE` when port 67 is taken, `-MP_ENODEV` when no netif has the address or after deinit, `-MP_ENOMEM` without a PCB and `-MP_EINVAL` when the pool .16 to .23 leaves the subnet or holds the server address. A failed init holds no PCB. The stock server ignored the bind result.
- **Options.** Router and DNS are off by default. `send_router` and `send_dns` turn them on for the next reply; N77 sets `send_dns` when the portal DNS listener exists. Every OFFER and ACK has message type, server identifier, subnet mask and a 24-hour lease. A NAK has the type and server identifier only. The stock server always sent a router and a DNS server.
- **Leases.** An OFFER holds its address for 10 s. A client gets its own address back, also after its lease ran out, unless another client took it. A new client gets a never-used address before an expired one. A REQUEST for an address outside the pool or held by another client gets a NAK, where the stock server stayed silent. RENEWING requests carry the address in `ciaddr` without option 50, which the stock server ignored. RELEASE frees the lease and wipes the MAC. A REQUEST naming another server drops this server's offer. Offers and leases end by `DHCPS_TICKS_MS64()`, a 64-bit monotonic millisecond clock: by default the pico-sdk boot timer, `to_us_since_boot(get_absolute_time()) / 1000`. It does not wrap, so after any idle time the first request frees every expired lease. A 32-bit tick compared by wrapping difference would read a full pool of expired leases as live after 24.8 days idle. The stock server shifted a 16-bit value and overflowed `int`.
- **Dual stack.** The RP2 port builds lwIP with `LWIP_IPV6` on, and `cyw43_cb_tcpip_init` fills only the IPv4 part of the `ip_addr_t` values it passes; their type byte is never set. The server reads only that part and builds typed IPv4 addresses from it. The PCB is IPv4.
- **Parsing.** Only the bytes received are parsed. The server requires BOOTREQUEST, Ethernet, a 6-byte unicast nonzero MAC, the magic cookie and a one-byte message type option found anywhere in the options. PAD is skipped and a truncated option ends the search. The stock server read the type at a fixed offset and replied to any `op`.
- **Redaction.** Nothing is printed; the stock server logged every client MAC and address. The table stores only MACs, and deinit wipes it. Replies clear `sname`, `file`, `ciaddr` and `siaddr` instead of echoing the client's bytes.

## Run

Run it with `nix build --no-link .#checks.x86_64-linux.netnative-dhcp-tests`, or locally:

```sh
nix develop -c bash experiment/netnative/test/dhcp/run.sh \
  <micropython source> <lwip source> "$PWD/experiment/netnative/patches/n50-ap-dhcp-server.patch" <scratch dir> [pico-sdk source]
```

`run.sh` copies the server out of the pinned MicroPython twice, unchanged and patched. It checks that the patch applies, that the pinned tree defines the server entry points in one file which `ports/rp2/CMakeLists.txt` lists once, and that the patched file has no print call. It builds `harness.c` against the patched server and the unmodified pinned lwIP core, with AddressSanitizer and UndefinedBehaviorSanitizer and plain at `-O2`, and runs both. The server is compiled with `printf`, `puts` and `fprintf` renamed, so the harness counts every call. It builds the harness once more with `LWIP_IPV6` on, sanitized, and runs it. The harness clock stands in for `DHCPS_TICKS_MS64`. With `ARM_CC` set and the pinned pico-sdk given, it compiles the patched server for the Cortex-M33 with the soft-float ABI, IPv4 only and dual stack, with the default pico-sdk clock, and requires the object to call `time_us_64`. `include-pico` stands in for the two headers the pico-sdk build generates. Then it plants 26 defects in copies of the patched server and requires the named case to fail each one on the dual stack build, by a `FAIL` line or by a sanitizer abort inside that case.

`wire.c` is the network: one lwIP instance with IP-layer netifs whose output goes to a queue. The AP netif has 192.168.4.1/24, a station netif 10.0.0.5/24, and four client netifs start without an address. All data is synthetic: locally administered MACs and RFC 1918 addresses.

## Cases

| Case | What it proves |
| --- | --- |
| bind | Init binds one PCB to port 67 on the AP netif with no router or DNS and an empty table, and a DISCOVER gets a broadcast OFFER from 192.168.4.1. Deinit returns the PCB. |
| bind failure | Port 67 taken: `-MP_EADDRINUSE`, no PCB kept, no answer, and a retry works once the port is free. No netif with the address: `-MP_ENODEV`. Server .20 inside the pool, a /28 and no mask: `-MP_EINVAL`; a /27 is accepted. No PCB left: `-MP_ENOMEM`. |
| ap only | A DISCOVER on the station netif, broadcast or unicast to the server address, gets nothing and changes no lease. The same DISCOVER on the AP netif gets an OFFER. |
| option selection | OFFER fields: BOOTREPLY, the client's xid, flags and MAC, cleared `secs`, `sname`, `file`, `ciaddr` and `siaddr`, the first pool address, exactly server identifier, mask and lease. `send_dns` and `send_router` add each option alone or both. A NAK has two options and no address. |
| lease reuse | Same address on a repeated DISCOVER and on INIT-REBOOT; RENEWING through `ciaddr`; NAK for another client's address, for an address outside the pool and for another subnet; the old address back after expiry; never-used before expired; taking an expired address frees the taker's offer and NAKs the old owner; RELEASE frees and wipes, and a RELEASE from another client changes nothing; the 10 s offer hold, renewed by a second DISCOVER; a REQUEST naming another server drops the offer. The clock starts 3 s before the 32-bit wrap. |
| saturation | Eight bound clients fill the pool. A ninth gets no OFFER and a NAK for each address. Bound clients still renew. An outstanding offer counts as taken until its hold ends. Once every lease ran out, a new client gets an address. |
| identifier redaction | A client host name and client identifier never appear in a reply or in the server structure, the MAC appears only in `chaddr`, and a full handshake, renewal, release and NAK print nothing. |
| deinit | The PCB leaves lwIP, the table and both option flags are wiped and status reads `-MP_ENODEV`. A request afterwards reaches nothing. A second deinit is harmless. A new init starts empty with options off. A zeroed structure reads not serving. |
| malformed input | Sixteen broken DISCOVERs get no answer and take no lease: too short, BOOTREPLY, not Ethernet, wrong `hlen`, zero or group MAC, bad cookie, no type, type of length 2 or value 0, INFORM, DECLINE, OFFER, an option running past the end, END before the type. REQUESTs without a usable address are dropped. Four forms the stock server mishandled are answered: PAD before the type, the type after another option, no END and a message longer than the receive buffer. |
| malformed input fuzz | 20,000 seeded messages from 20 clients with random flips, truncation, extension and clock jumps. At most one reply each, always a well-formed OFFER or ACK in the pool or a NAK without an address. No client holds two bound leases. Nothing printed. |
| lwip client | Four lwIP DHCP clients bind four distinct pool addresses with a /24 mask and no gateway, renew by unicast past T1 and keep their address, and a release frees the lease. |
| long idle | A full pool of leases, then 30 days without a request: the next DISCOVER gets an OFFER. The same after refilling the pool and 50 more days, past 2^32 ms since boot. A full pool of outstanding offers, then 30 days: an OFFER. A 10 s offer hold across the 32-bit boundary still ends between 9,999 and 10,001 ms. |
| dual stack | With type bytes 0x00, 0x06, 0x2e, 0xa5 and 0xff left in the addresses, as the driver leaves them, init binds, the server and mask are typed IPv4, the PCB is IPv4, and DISCOVER and REQUEST get OFFER and ACK from 192.168.4.1 with the right mask. Every other case also starts from poisoned addresses. Run in both builds. |

## Differential

`diff.c` runs the same seeded scripts against the stock and the patched server: complete handshakes, repeated DISCOVERs from bound clients, INIT-REBOOT for the client's own address and REQUESTs for random addresses near the pool from clients without a lease, for 12 clients against 8 addresses. 200 seeds of 200 steps give about 25,000 replies. After mapping the patched server's NAK to "no reply", the transcripts must be equal. The run reports the reply, ACK and NAK counts. Offer holds, expiry, RELEASE, RENEWING and a second address for a bound client are left out, because there the servers differ by design.

## Not covered here

Device evidence for H02: real phones and laptops against the patched server, DHCP renewal across their own timers, and whether any client needs a reply padded to 300 bytes (neither server pads). Only `tufty2350-ctf` has the patch, and its check shows that it is linked there. The receive buffer stays on the lwIP callback stack, about 548 bytes, as in the stock server. Expiry has no timer: a lease or offer is freed by the next request after it ends, which is all a client can observe. A port without the pico-sdk must define `DHCPS_TICKS_MS64` with a 64-bit monotonic clock. The Arm compile uses stand-ins for the generated pico-sdk headers, so a firmware link stays to prove.
