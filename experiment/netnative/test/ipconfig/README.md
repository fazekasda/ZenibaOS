# Station IPv4 addressing host harness (N48)

`harness.c` tests `firmware/net/ipconfig.c` on the build host, together with the station adapter `station.c` (N22) and the resolver `resolver.c` (N23). No board is involved. All three are compiled unchanged against the pinned `cyw43.h` and lwIP headers and linked with the pinned lwIP core, DHCP client and DNS included, after [`../../patches/lwip-dns-flush.patch`](../../patches/lwip-dns-flush.patch). The harness uses the station harness's `include/` directory and copies its fakes:

- **Lock.** `CYW43_THREAD_ENTER` and `CYW43_THREAD_EXIT` count a depth. lwIP's `LWIP_ASSERT_CORE_LOCKED` and `cyw43_tcpip_link_status` count a violation when the lock is not held, every fake `cyw43_wifi_*` call counts one when it is. The resolver's port lock is the same lock.
- **Driver.** `cyw43_wifi_set_up` adds the station netif and starts DHCP as `cyw43_cb_tcpip_init` does. A power cycle removes the netif.
- **Network.** The netif works at the IP layer and queues its output. A small DHCP server leases 10.0.0.100/24 with two DNS servers, 10.0.0.53 and 10.0.0.52, and counts RELEASE messages. DNS queries stay on a queue; the harness answers them from any source address.

A small model of `station.rs` advances the interface epoch when an UP reading is followed by one that is not up and hands the new epoch to `zn_resolver_epoch()`, as the core 0 step does.

Run it with `nix build --no-link .#checks.x86_64-linux.netnative-ipconfig-tests`, or locally:

```sh
nix develop -c bash experiment/netnative/test/ipconfig/run.sh \
  "$PWD/firmware/net" <cyw43-driver source> <lwip source> \
  "$PWD/experiment/netnative/patches/lwip-dns-flush.patch" <scratch dir>
```

`run.sh` builds the harness with AddressSanitizer and UndefinedBehaviorSanitizer and plain at `-O2`, and runs both. With `ARM_CC` set it compiles `ipconfig.c` for the Cortex-M33 with the soft-float ABI. It then plants 15 defects in copies of `ipconfig.c`, `ipconfig.h` and `station.c` and requires the named case to fail each one.

## Cases

| Case | What it proves |
| --- | --- |
| check rules | A table of configurations at each limit gives the expected reason: prefix 0, 1, 30, 31, 32; the subnet's network and broadcast address as address, gateway and DNS; 0/8, 127/8, 224/4 and 240/4; a gateway outside the subnet or equal to the address; a DNS server equal to the address. Each missing field, unknown field bits and NULL are MISSING, and `zn_ipconfig_static()` refuses them. |
| differential | 400,000 generated configurations, biased to subnet edges and special first octets, against an independent octet-by-octet statement of the rules. Every reason must come up more than 1,000 times. |
| dhcp to static | A bound lease is released (one DHCPRELEASE) and DHCP stops before the static address, netmask, gateway and DNS server take effect; the lease's second DNS server is cleared. No driver call. One observation is not up, so the epoch advances, then UP with the snapshot showing the static values and DHCP off. No lease traffic for 4,000 s. Static to another static does the same. |
| static to dhcp | The static address, netmask, gateway and DNS servers are cleared at once and DHCP starts. Not up until the server's lease, then UP with the lease's values. DHCP while already DHCP changes nothing. |
| same name stale DNS | The lease's DNS server answered `a.test` and `b.test` is in flight. Static with the lease's own address and a different DNS server still ends the epoch: the in-flight lookup ends CANCELLED, `a.test` asks the new server instead of reusing the cached answer, and the old server's late answer to `b.test` completes nothing. Back to DHCP, the static server's answers are dropped the same way. |
| invalid before disruption | Invalid and incomplete configurations, from DHCP and from static, leave the adapter state byte for byte, the netif, DHCP, DNS servers, UDP PCBs, the wire, the epoch and the resolver cache as they were. |
| static before join | Set while the radio is off: no driver call. The join applies it after the driver starts DHCP, before association, so no DISCOVER is ever sent. UP once associated. |
| leave and rejoin keep static | Leave keeps the static address and does not restart DHCP. Rejoin and a radio power cycle come back UP with it and no lease traffic. After a return to DHCP, leave restarts DHCP as N22 does. |
| no stale up | In static mode, a running DHCP client or another address on the netif reads not up. In DHCP mode the old static address on the netif reads not up while the server NAKs, until a real lease. |
| dhcp start fault and retry | With every UDP PCB taken, pinned lwIP's `dhcp_start()` returns ERR_MEM. From DHCP with a bound lease, `zn_ipconfig_dhcp()` returns OK and leaves the lease alone. From static, it returns NO_SPACE, twice in a row: no static fields, address, netmask, gateway or DNS servers remain, DHCP is off, no DISCOVER, the snapshot shows no address and DHCP off, and the epoch ends once. With a PCB free again, a retry starts the client and the lease comes UP. A further call changes nothing. |
| lock ownership | Every call, with the radio on and off and on refusal, returns with the lock released, no violation and no nesting. |

## Mutants

| Mutant | First case that fails |
| --- | --- |
| a gateway equal to the address passes | check rules |
| a network or broadcast address passes | check rules |
| prefix 31 passes | check rules |
| a DNS server at the subnet's network or broadcast address passes | check rules |
| DHCP is not stopped before the static address | dhcp to static |
| the other DNS servers are not cleared | dhcp to static |
| a static configuration does not end the epoch | same name stale DNS |
| the static address stays while DHCP starts | static to dhcp |
| DHCP does not start | static to dhcp |
| a `dhcp_start()` failure is ignored | dhcp start fault and retry |
| DHCP mode always counts as done, so a failed start cannot be retried | dhcp start fault and retry |
| only missing fields are refused | invalid before disruption |
| a join does not apply the static configuration | static before join |
| leave restarts DHCP in static mode | leave and rejoin keep static |
| static mode reads UP with any address | no stale up |

## Differences from the device configuration

The same as the station harness: no Ethernet, ARP or DHCP address conflict detection, `MEM_ALIGNMENT` 8. The Arm compile proves that `ipconfig.c` builds for the target, not that it links into an image. No image includes it yet.
