# Access point adapter host harness (N49)

`harness.c` tests `firmware/net/ap.c` on the build host. No board is involved. `ap.c` is compiled unchanged against the pinned `cyw43.h` (cyw43-driver in `reference/tufty2350/sources.nix`) and the pinned lwIP headers, with the port headers of the [station harness](../station/README.md). The `cyw43_wifi_ap_set_*` setters are the driver's own inline functions. The harness links the unmodified lwIP core and fakes the driver calls `ap.c` makes, following `cyw43_ctrl.c`, `cyw43_ll.c` and `cyw43_lwip.c` at the pinned commit:

- **`cyw43_wifi_set_up(AP, true)`** powers the radio when no interface is up, runs `ap_init`, adds the netif at `CYW43_DEFAULT_IP_AP_ADDRESS` with `CYW43_DEFAULT_IP_MASK`, sets the interface bit and raises the BSS. `ap_init` keeps the old settings while the BSS is up and silently skips a non-open key over 64 bytes. The call returns nothing.
- **`cyw43_ensure_up`** powers the chip when it is off, and counts every power attempt. `cyw43_wifi_on` and `cyw43_wifi_ap_set_up` both run it, so `set_up(AP, false)` on an idle radio powers it (`cyw43_ctrl.c:576` and `701`).
- **`cyw43_wifi_set_up(AP, false)`** lowers the BSS, removes the netif and clears the bit. The radio stays powered and `cyw43_t` keeps the key.
- **`cyw43_wifi_ap_get_max_stas` and `_get_stas`** leave the count untouched with the radio off and set it to 0 on an ioctl error.
- **Boot state.** Each case starts from what the RP2 port's `main.c` leaves: WPA2 with the key `picoW123`, channel 3.

The fake records what the radio holds when the BSS goes up. Faults: the radio does not power, the netif is added but not up, the netif gets another address, the bit survives a stop, the limit read fails or leaves the count untouched. The lock is the station harness's counting fake.

Run it with `nix build --no-link .#checks.x86_64-linux.netnative-ap-tests`, or locally:

```sh
nix develop -c bash experiment/netnative/test/ap/run.sh \
  "$PWD/firmware/net" <cyw43-driver source> <lwip source> <scratch dir>
```

`run.sh` builds the harness with AddressSanitizer and UndefinedBehaviorSanitizer and plain at `-O2`, and runs both. With `ARM_CC` set it compiles `ap.c` for the Cortex-M33 with the soft-float ABI. It then plants thirteen defects in copies of `ap.c` and requires the named case to fail each one.

## Cases

| Case | What it proves |
| --- | --- |
| open by omission | A configuration with no key starts `CYW43_AUTH_OPEN` with key length 0, over the boot WPA2 key, which is wiped from `cyw43_t`. SSID and channel reach the radio. |
| protected mode | 8-, 14- and 63-byte printable keys start `CYW43_AUTH_WPA2_AES_PSK` with exactly that key. |
| invalid key no downgrade | An explicit empty key and keys of 7 or 64 bytes or with bytes 0x00, 0x1f, 0x7f or 0x80 are refused before any driver call; the driver keeps WPA2 and its key, nothing goes up. So are SSIDs of 0 or 33 bytes, a missing SSID or configuration, and channels 0 and 14, with or without a key. 32-byte SSIDs and channels 1 and 13 are accepted. |
| configure before activation | A start while the access point is up is refused with no driver call, because `ap_init` would keep the old settings. After a stop, the new SSID, security and channel are what goes up. A start while the station interface is up is refused. |
| interface bits | A radio that does not power fails the start with one power attempt and no down call. A netif that is not up and a wrong address fail the start, take the interface down and wipe the key. A bit cleared after start reads not ready. |
| default address | Observation gives 192.168.4.1/24, SSID, channel and MAC, and no gateway, DNS, BSSID or RSSI. Mode, phase, cause, DHCP, power, epoch and sequence stay as they were. After a stop nothing is valid. |
| station limit | The limit read after start is kept (4 and 10); a failed or untouched read gives 0. The station list returns the associated MACs up to the capacity, 0 when the limit cannot be read, and refuses without an active access point. |
| teardown | An idle stop, a repeated stop and a stop after a failed power-up make no driver call and no power attempt, and still wipe the key. A partly active interface, only the bit or only the netif, is taken down with the key wiped. Stop lowers the BSS, removes the netif, clears the bit, wipes the driver's key and the adapter state, and is idempotent. A bit that survives is reported as a driver failure, with the key wiped anyway. |
| lock ownership | Every entry point returns with the lock released, never nests it and never calls the driver with it held, on every fault path. |
| no key copy | Neither the adapter state nor the snapshot holds the key. |

## Mutants

| Mutant | First case that fails |
| --- | --- |
| an explicit empty key opens the access point | invalid key no downgrade |
| non-printable key bytes are accepted | invalid key no downgrade |
| channel 14 is accepted | invalid key no downgrade |
| the driver's old key is not wiped before an open start | open by omission |
| a key starts the access point open | protected mode |
| a start while the access point is up is allowed | configure before activation |
| the address is not checked after start | interface bits |
| observation reports a gateway | default address |
| an untouched limit is kept as is | station limit |
| stop does not wipe the key | interface bits |
| a surviving interface bit is not reported | teardown |
| stop calls the driver with nothing to take down | interface bits |
| observation keeps the lock | invalid key no downgrade |

## Not covered here

The fake follows the pinned sources; it is not the driver. Device-only evidence for H02: the firmware's actual `maxassoc` on the retail module, the security clients negotiate in open and protected mode (the driver treats WPA2 mixed like WPA2 AES; whether clients see WPA/WPA2 mixed needs a capture), that a protected to open restart, and open to protected, leaves no client associated with the old security, unsupported-channel behaviour per country, and whether the radio raises the BSS within the time the caller allows. The stock netutils DHCP server that `cyw43_cb_tcpip_init` starts with `CYW43_NETUTILS` is N50's to replace. The Arm compile proves `ap.c` builds for the target, not that it links into an image. No image includes `ap.c` yet.
