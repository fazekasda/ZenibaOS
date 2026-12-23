# Station adapter host harness (N22)

`harness.c` tests `firmware/net/station.c` on the build host. No board is involved. `station.c` is compiled unchanged, with `ipconfig.c` (N48) that it calls, against the pinned `cyw43.h` (cyw43-driver in `reference/tufty2350/sources.nix`) and the pinned lwIP headers, so `cyw43_t`, the `CYW43_*` values and the prototypes are the driver's own. The harness links the unmodified lwIP core with its DHCP client and DNS, and three fakes:

- **Lock.** `CYW43_THREAD_ENTER` and `CYW43_THREAD_EXIT` count a depth. lwIP's `LWIP_ASSERT_CORE_LOCKED` and the fake `cyw43_tcpip_link_status` count a violation when the lock is not held. Every fake `cyw43_wifi_*` call counts one when it is held, because the real calls take the lock themselves.
- **Driver.** `cyw43_wifi_set_up` adds the station netif and starts DHCP as `cyw43_cb_tcpip_init` does, and resets power management to `CYW43_DEFAULT_PM` when it powers the radio, as the driver does. It sets `cyw43_poll` when it powers the radio; a leave with `cyw43_poll` NULL powers it as `cyw43_ensure_up` would. Join, leave, power, RSSI and BSSID calls can fail on request. The harness counts the RSSI and BSSID commands and moves `sys_now()` itself. Link events run under the lock, as the driver's PendSV handler does. `cyw43_tcpip_link_status` is the pinned function, so a netif that is up with any address reads `CYW43_LINK_UP`.
- **Network.** The netif works at the IP layer and queues its output. A small DHCP server answers DISCOVER with OFFER and REQUEST with ACK or NAK, so lwIP binds, renews and reboots real leases.

Run it with `nix build --no-link .#checks.x86_64-linux.netnative-station-tests`, or locally:

```sh
nix develop -c bash experiment/netnative/test/station/run.sh \
  "$PWD/firmware/net" <cyw43-driver source> <lwip source> <scratch dir>
```

`run.sh` builds the harness with AddressSanitizer and UndefinedBehaviorSanitizer and plain at `-O2`, and runs both. With `ARM_CC` set it compiles `station.c` for the Cortex-M33 with the soft-float ABI. It then plants fourteen defects in copies of `station.c` and requires the named case to fail each one.

## Cases

| Case | What it proves |
| --- | --- |
| power before association | The driver sees `set_up`, `pm`, `join` in that order, and the radio holds the policy when the join starts: `CYW43_NONE_PM` by default, `CYW43_AGGRESSIVE_PM` with power saving. A change applies at once while the interface is up and waits for the join otherwise. A refused policy does not stop the join (V1) and leaves the snapshot's power bit clear. Open networks join with `CYW43_AUTH_OPEN`. |
| first join and lease | Joining, then associated without an address, then up after OFFER and ACK, with address, netmask, gateway, DNS, RSSI, MAC, BSSID, SSID and DHCP state. The fields that `station.rs` owns stay as they were. |
| stale GOT_IP | After the driver drops and rejoins by itself, lwIP keeps the old address while DHCP reboots and the driver reads `CYW43_LINK_UP`. The adapter reads not up until the server confirms. With a NAK, it stays not up until a new lease. |
| down edge | A dropped link reads down and clears every address reading. Each `CYW43_LINK_*` value and unknown values map to the right reading. The same address after a down edge reads up with no extra observation. |
| fresh lease after leave | A leave clears the address at once, before the driver reports the link down. A join or rejoin to another network never reads up with the old address. |
| changed address | A renewal with the same address stays up. A renewal that changes it gives exactly one observation that is not up, then up with the new address. |
| driver refusal | A refused join or rejoin returns the driver error and is reported once. A radio that does not power up, a missing configuration, a 0- or 33-byte SSID and a 65-byte key are refused; the invalid ones before any driver call. 32-byte SSIDs and 64-byte keys are accepted. A failed leave is not an error. |
| leave with the driver down | With the driver down (`cyw43_poll` NULL) a leave or the leave of a rejoin calls no driver function, so the chip is not powered (every ioctl powers it first), and the snapshot loses the network. With the driver up the leave reaches it. |
| rssi failure | A failed or out-of-range RSSI leaves its valid bit clear and the value 0; the address stays valid. A failed BSSID read does the same. |
| radio command rate | Over 1,000 passes of 5 ms an up link asks for the signal 5 times and not at all for the BSSID. Failed reads are not repeated on every pass either, and clear their valid bits and bytes. |
| radio readings follow | A changed RSSI shows within 1 s. A new BSSID shows at once after a rejoin and after the driver lost and found the link, and within 10 s while the link stays up (roaming). After a leave, an observation before the link event carries neither, also with a static address. |
| lock ownership | Every entry point returns with the lock released and no violation, on success and failure paths, and never nests it. The fakes detect both kinds of misuse. |
| channel and bssid | An ordinary join and a join with a BSSID and the default channel pass `CYW43_CHANNEL_NONE`, never 0, which the driver would turn into a chanspec. Explicit channels pass unchanged, with and without a BSSID, by join and by rejoin. The BSSID reaches the driver. |
| no key copy | Neither the adapter state nor the snapshot holds the key. |

## Mutants

| Mutant | First case that fails |
| --- | --- |
| the power policy is not applied | power before association |
| `LINK_UP` reads up without a DHCP lease | stale GOT_IP |
| a changed address is not reported | changed address |
| leave does not release the lease | fresh lease after leave |
| a refusal is not reported | driver refusal |
| a failed RSSI read is reported as valid | rssi failure |
| the signal is read on every pass | radio command rate |
| a join keeps the old readings | radio readings follow |
| a lost link keeps the old readings | radio readings follow |
| a leave keeps the old readings | radio readings follow |
| leave keeps the lock | fresh lease after leave |
| channel 0 is passed to the driver as 0 | channel and bssid |

## Differences from the device configuration

`include/lwipopts.h` turns off Ethernet and ARP, and with them DHCP address conflict detection, because the fake netif works at the IP layer. `MEM_ALIGNMENT` is 8 for the 64-bit host. `include/cyw43_configport.h` supplies the port settings the RP2 build takes from MicroPython: the lock macros and the errno values. The Arm compile uses the same headers, so it proves that `station.c` builds for the target, not that it links into an image. No image includes `station.c` yet.
