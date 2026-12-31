# Firmware size budget (SET-BUDGET)

The U03 settings audit ([`experiment/setup/audit.py`](../experiment/setup/audit.py)) and the V1 candidate audit ([`experiment/candidate/audit.py`](../experiment/candidate/audit.py)) hold two size limits. Both compare what [`layout.py`](../experiment/storage/layout.py) measures for the linked image against the 2 MiB firmware partition of [`zeniba_layout.h`](../firmware/storage/zeniba_layout.h) (`ZF_FIRMWARE_BYTES` = 2,097,152 B).

| Limit | Value | Fails when |
| --- | --- | --- |
| `GROWTH_MAX`: firmware use added over the U01 image | 96 KiB = 98,304 B | growth is 0 or less, or over 98,304 B |
| `FREE_MIN`: bytes left in the firmware partition | 384 KiB = 393,216 B | fewer than 393,216 B are free |

Both live in `size_budget()` in each audit. Until this change the growth limit was 64 KiB and the free space was only reported. U02 and U04 keep their 64 KiB growth limit. Every other audit check is unchanged: static SRAM equal to U01's, no function added or changed in size, the frozen module names, the candidate's growth within 256 B of the U02, U03 and U04 growth added up, and the S02 layout.

## Why the limit moved

The growth limit is a tripwire for frozen Python. It is not a flash limit. The 64 KiB dates from U03's first image (`1135e01`), which froze only Boot apps, Set clock and the file browser and grew by 8,368 B ([settings notes](settings-files.md#image-audit)). The settings pages are larger. The table gives the audit figures from the build host on 13 December 2026, for `main` and the heads of the two open settings PRs. Each row is a separate build. U01 is the same image in all of them: 1,592,340 B used, 504,812 B free.

| Image | Commit | Growth over U01 | Firmware use | Free |
| --- | --- | --- | --- | --- |
| U03 | `main` at `5a5fec9` | +20,120 B | 1,612,460 B | 484,692 B |
| Candidate | `main` at `5a5fec9` | +25,084 B | 1,617,424 B | 479,728 B |
| U03 | SET06 Wi-Fi page (#53) at `8cfffd47` | +47,472 B | 1,639,812 B | 457,340 B |
| Candidate | SET06 Wi-Fi page (#53) at `8cfffd47` | +52,436 B | 1,644,776 B | 452,376 B |
| U03 | SET07 Power page (#54) at `2840009` | +28,764 B | 1,621,104 B | 476,048 B |
| Candidate | SET07 Power page (#54) at `2840009` | +33,712 B | 1,626,052 B | 471,100 B |

Against `main`, the Wi-Fi page adds 27,352 B to the candidate and the Power page adds 8,628 B. These two numbers are measured.

Both pages together, measured on the merge of `main` at `6237248` into #53 (the Wi-Fi page with its review fixes and the Power page):

| Image | Growth over U01 | Firmware use | Free |
| --- | --- | --- | --- |
| U03 | +57,100 B | 1,649,440 B | 447,712 B |
| Candidate | +62,048 B | 1,654,388 B | 442,764 B |

That is 36,964 B of candidate growth over `main` at `5a5fec9`: the two increments above plus about 1,000 B from the Wi-Fi review fixes.

SET08's Profile page, measured on `main` at `a84aa29` (the merge of #53, the same firmware sources as the row above) with `zeniba_profile` added:

| Image | Growth over U01 | Firmware use | Free | Over `main` |
| --- | --- | --- | --- | --- |
| U03 | +62,496 B | 1,654,836 B | 442,316 B | +5,396 B |
| Candidate | +67,428 B | 1,659,768 B | 437,384 B | +5,380 B |

The measured 62,048 B leaves 3,488 B under the old 64 KiB limit. Before Date & time and Profile were built, the remaining settings pages (Date & time, Profile, System) and the guest API were projected to bring the candidate's growth over U01 to about 81 to 94 KB.

SET09B's Date & time page, measured on the merge of `main` at `fc3cf90` (Wi-Fi, Power and Profile pages) into `v1/SET09B-clock`, 13 December 2026. All four pages are in one image:

| Image | Growth over U01 | Firmware use | Free | Over `main` |
| --- | --- | --- | --- | --- |
| U03 | +73,732 B | 1,666,072 B | 431,080 B | +11,236 B |
| Candidate | +78,672 B | 1,671,012 B | 426,140 B | +11,244 B |

"Over `main`" is against the Profile figures above; after them, `fc3cf90` changed no firmware source. That leaves 19,632 B under 96 KiB for System (SET10) and the guest API. This is a margin, not an open allowance.

SET10's System page, measured on `v1/SET10-system` from `main` at `10ef699` (the merge of #56), 13 December 2026. All six pages are in one image:

| Image | Growth over U01 | Firmware use | Free | Over `main` |
| --- | --- | --- | --- | --- |
| U03 | +83,744 B | 1,676,084 B | 421,068 B | +10,012 B |
| Candidate | +88,676 B | 1,681,016 B | 416,136 B | +10,004 B |

"Over `main`" is against the Date & time figures above. That leaves 9,628 B under 96 KiB for the guest API, and 22,920 B above the 393,216 B free floor.

HF16 (the parser takes no shared arena) changed C code, not the frozen modules. Against the candidate before it, firmware use fell by 112 B, from 1,688,468 B to 1,688,356 B, and static SRAM by 120 B, to 232,352 B. The candidate keeps 408,796 B free, 15,580 B above the floor, and its growth over U01 is 88,652 B of the 98,304 B allowed.

## Why the free-space floor

`GROWTH_MAX` is relative to U01, so it cannot see U01 itself growing. `FREE_MIN` is an absolute floor on the partition. With U01 as measured, a candidate at the full 98,304 B of growth would use 1,690,644 B and leave 406,508 B free, which passes the 393,216 B floor. The floor therefore fails first only if U01 also grows by more than 13,292 B. Either check failing means the budget needs a new decision. Do not raise a limit to make a page fit without one.

## The CTF image

`tufty2350-ctf` is outside the growth limit. It keeps at least 393,216 B (384 KiB) of the partition free, which its [audit](../experiment/netnative/audit.py) checks on the linked image. The other native networking images keep 327,680 B. With the CTF store and mailbox frozen in, the datagrams of CTF16, the answer deadline of CTF28 and the three fixes of 31 December 2026, the image leaves 421,920 B free, 28,704 B above its floor. Every later change keeps it above the floor or states the shortfall in `CTF_SHORT` ([rule](ctf-flash.md#rule)).

## Tests

`nix build .#checks.x86_64-linux.size-budget-tests` runs [`experiment/candidate/test/size_budget.py`](../experiment/candidate/test/size_budget.py) against both audits. It checks both limits at the boundary: 98,304 B growth and 393,216 B free pass, 98,305 B growth or 393,215 B free fail, each failing only its own check and naming the measured value and the limit. Growth of 0 or less fails. It also checks that `main()` passes every `size_budget()` result to `expect()` and that no other check reads the limits.

The image audits `tufty2350-u03-settings` and `tufty2350-v1-candidate` run the same checks on the built images.
