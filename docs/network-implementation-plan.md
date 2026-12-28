# Tufty 2350 native networking release candidate

Build one **station-mode RC** using the existing `tufty2350-netnative` target.
The [project brief](project-brief.md) requires saved Wi-Fi, outbound verified
HTTPS and an independent worker that survives foreground changes. Keep V1
as the default and rollback image. The RC makes no hotspot, server or
general socket compatibility claim.

## Starting point

The release candidate (RC) is commit `2976126d9197d874a406ed8e8ac0cdd7fdd80cd4` of
`main`, frozen on 28 December 2026. The maintainer decided on 26 December that
the commit on which 300 repeats of every blocking emulator check pass becomes
the RC. That is this one ([E20 result](emulator-implementation-plan.md#before-the-station-rc)).
**No badge has run it**, and H01 is open. The digests are [below](#rc1--verify-and-freeze-the-image),
the limits in [one list](#known-limits-of-the-rc).

**Replaced:** the proof of concept of 23 December 2026, commit `a7f2639`. It is
the image tested on 22 December (`0813df3`, PR #196) plus the fix for the fault
that test found. No badge has run that image either. The RC has these changes
that it lacks:

| Change | Pull request |
| --- | --- |
| K02: the frozen bench modules are gone, which frees flash | #229 |
| K03: a guard for the stack of core 0, a larger stack, and no Wi-Fi records in its frames | #230 |
| K04, K05, K07: a stopped app's transfers all end, only system code controls the network, and the radio is asked for signal and BSSID only when due | #232 |
| K06: a larger receive pool, a limit for segments out of order, and a deadline for closed connections | #234, merged with #243 |
| K08: recovery from a radio chip that stops answering | #240, merged with #243 |
| K09: the network is polled while the shell waits, and a failed shutdown is tried again | #238, merged with #243 |
| K11: a Rust panic is recorded and restarts the badge | #237, merged with #243 |
| K16: HOME held ends a stuck app | #244 |
| A pending launch blocks only its own app | #241, merged with #243 |
| GH01, GH03: the launcher as a grid of icons | #217, #226 |
| CTF30: no shared parser memory, so an app and a worker can load at the same time | #260 |
| E18: recovery prints a rescue command that `picotool` accepts | #320 |
| A scan is refused while the network service does not run | #347 |
| One core at a time in FatFs and littlefs | #364 |
| Both formats in the shell's recovery menus stop the apps first and shut out the files they left open | #372 |

The V1 rollback image changed too, with GH01, GH03, HF16 (#266, the same parser
fix) and E18.

- N45 and N46 merged production service wiring, image inspection and
  [host parity checks](../experiment/netnative/README.md). Station candidates
  and open-branch instructions from before those merges are obsolete.
- N81 audits a separate full-feature image. That image is 99,304 bytes short
  of the reserve, which does not establish a deficit in the station image.
  The RC keeps 355,824 bytes free, 28,144 above the reserve
  ([native reference](network-native-reference.md#images)). Keep the
  existing budgets.
- N84–N92 added radio integration behind a gate. N93 (PRs #191 and #194)
  covers pending selection cleanup on that gated path, and N91 (PR #193)
  makes its concurrent exclusion liveness check reliable. Both are in the
  frozen base. Leave the gate off.
- PR #192 fixed the scan regression that stopped H01 on the first native
  image. PR #196 arms a watchdog around every network stop and keeps
  exceptions out of cyw43 waits. Both are in the frozen base. No additional
  feature PR is a known prerequisite.

## RC1 — Verify and freeze the image

The image is frozen at `2976126d9197d874a406ed8e8ac0cdd7fdd80cd4`. To reproduce it,
use a clean checkout of that commit. The pull request that records this freeze
changes documents only. It and all later commits on `main` are not the RC.
Run the locked builds and checks on x86_64 Linux. The explicit native build
keeps the candidate separate from the default V1 output.

```sh
git switch --detach 2976126d9197d874a406ed8e8ac0cdd7fdd80cd4
git rev-parse HEAD
git status --short   # must print nothing
nix build
nix build .#tufty2350-netnative --out-link result-native
nix build --no-link \
  .#checks.x86_64-linux.tufty2350-netnative \
  .#checks.x86_64-linux.tufty2350-netnative-service-link \
  .#checks.x86_64-linux.tufty2350-netnative-full-service-link \
  .#checks.x86_64-linux.netnative-service-workflow \
  .#checks.x86_64-linux.netnative-parity
nix flake check
sha256sum result/zenibaos-v1-candidate.uf2 result-native/zenibaos-netnative.uf2
```

Require the production service and worker handover in the ELF, no legacy
fallback, unchanged storage offsets and V1 digest versus the retained
baseline, and at least 320 KiB native and 384 KiB V1 flash headroom.
Record actual headroom and SRAM use. The Python shell adapter alone cannot
prove production behavior. Check the production workflow and parity results
for a single paced GET, correct payload and terminal result, save versus
reconnect, failed trial, and TLS rejection with unset time, wrong hostname
or untrusted issuer.

Fix only failures affecting these requirements or required checks. Follow
the [repository workflow](../AGENTS.md) for fixes and rerun on the merged
revision. Record any blocked command and error. Retain the two UF2s outside
Git with the commit, digests and check results. **This completes image
creation.** Label the candidate awaiting retail validation.

| Freeze | Commit | Native image `tufty2350-netnative`, UF2 SHA-256 | Rollback `tufty2350-v1-candidate`, UF2 SHA-256 |
| --- | --- | --- | --- |
| **RC, 28 December 2026** | `2976126d9197d874a406ed8e8ac0cdd7fdd80cd4` | `0162b3ff4a443a94832326e79a9e2dd3a9bb536a9e2ef040245f2a8d9a470d1d` | `1c0fd4b2cbb9dfd0fb51629967dad94fb3934c5be762c392d9f31cbcc6061695` |
| Replaced: proof of concept, 23 December 2026 | `a7f2639` | `cd5d47c3e2d81605049fc6c4c1d2f723be6670e3cbe85ad213430454f018536b` | `4b10b217c03ac8934a3f2bb691ad135f87fbf753d521f879d62803f2a8f1deeb` |

V1 stays the default and the rollback image. At the RC commit it keeps 408,796
bytes free. No badge has run either image of the RC.

**Second build.** On 28 December 2026 `nix build --rebuild` of
`.#tufty2350-netnative` at the RC commit gave the same bytes as the first build.
It took 7 minutes with the older images that it starts from. Both builds ran on
the same machine, so this does not show that another machine gives the same
bytes.

**Build without reused objects.** The normal builds reuse compiled objects of an
older image. On 28 December 2026 both images were also built as the
[`uncached` variant](reference-build.md#shared-objects-between-images), which that
document asks for before a release. `diff -r` found no difference for the native
image or for V1. This was the same machine too.

**Full power cut sweep.** The [README](../tools/sim/README.md#power-cuts) asks for it
after a change of the volumes and before a release. It ran on the native image of
the RC on 28 December 2026 and passed, with the same counts as on 25 December. So
#364 and #372 did not change what a cut does to these four saves. It is an emulator
result, and the damage it finds is in the [known limits](#known-limits-of-the-rc).

The release will be the source tag `station-rc1`. It has not been pushed and
needs its own yes from the maintainer. No UF2 is published, because PicoVector
has no license. Build the image with the commands above and compare its digest.

## RC2 — Validate those bytes on one retail badge (H01)

Requires explicit flash authorization. Verify backups of both volumes and
the rollback image first. Use one Tufty 2350, one laptop and two selectable
Wi-Fi profiles. Run V1 and the frozen candidate against the same
[paced fixture](paced-transfer-fixture.md). Capture USB logs and peer counts.

1. Boot Clock and Minutely from saved settings. Verify association, DHCP,
   DNS and verified HTTPS. Swap foreground during a paced download. Require
   the same independent worker and connection, one GET, correct bytes and
   one completion. Repeat across foreground failure and display blanking.
2. Save another network mid-transfer. Finish on the original connection,
   then explicitly reconnect and fetch on the new network. Check persistence
   after reboot, USB edits on eject, scan, failed trial and retry.
3. Compare two concurrent TLS transfers, time sync during traffic, invalid
   clock and certificate rejection, owner stop, Sleep/wake, USB recovery
   and GC. Record timing, memory peaks and any divergence.

Stop on a reproducible regression and fix that path before repeating H01
on a new digest. Keep a redacted report identifying board, images, setup,
expected and observed behavior and untested cases. Host results alone leave
H01 open.

The [H01 report](evidence/station-rc1-h01-report.md) records the runs on one
retail badge, all with images older than the RC. H01 is open on the RC. It is
planned for early January 2027, in one session with
[E21](emulator-badge-comparison.md).

## Known limits of the RC

This is the one list. It holds for `tufty2350-netnative` at the RC commit, and
the last point for its rollback image.

- **No badge has run it.** Every emulator pass is an emulator pass and no
  hardware pass. The bench results in the [H01 report](evidence/station-rc1-h01-report.md)
  come from older images and one badge.
- **A file that a stopped or slept app left open can overwrite newer data.** Its
  late close writes the old content back, with no error. In the emulator all 10
  runs that got as far as the new save lost it. **Rule for app authors: save with
  `with open(...)`, or call `flush()` right after opening and after each write.**
  The fix comes after the RC ([details](file-access.md#open-finding-a-stopped-apps-file-when-the-app-starts-again-or-its-package-is-deleted)).
- **Deleting a package in Files while its app has an unsaved file open can damage
  a file that is saved later.** The late close can give the new file a wrong
  length or another file's data. This was read in the source and not tried. After
  such a delete, press RESET before anything new is saved. A soft reset is not
  enough ([details](file-access.md#open-finding-a-stopped-apps-file-when-the-app-starts-again-or-its-package-is-deleted)).
- **A power cut during a write to the public volume can damage it.** The volume can
  become unreadable, or files can be lost while the badge offers no recovery. Only
  a Wi-Fi save was tested, in the emulator
  ([E14](emulator-implementation-plan.md#e14-power-cuts), [what to do](network-config.md#what-a-successful-save-means)).
  An app that saves on `/system` and a copy in USB disk mode write the same kind of
  sectors, so expect the same risk there. Do not remove the power or press RESET
  during any of them.
- **`zeniba_recovery.menu()` at the console does not stop the apps before it formats
  a volume**, and does not shut out their open files. Only the shell's menus do.
  Format in the shell's recovery screen instead. If you need the console menu, press
  RESET with C held first, so that no saved app starts. Stopping the apps is not
  enough, because their files stay open ([details](launcher.md#stopping-before-format-and-disk-mode)).
- **Some file calls still wait with interrupts disabled, and can then hang both
  cores until RESET.** These are closing a file or a listing, mounting,
  unmounting, `tell()` on littlefs, also inside `seek()`, and the loader's files
  lock at an import from a package ([details](file-access.md#with-interrupts-disabled)).
  Use no files with interrupts disabled.
- **The scan refusal does not cover a plain `_thread` on core 1 that a developer
  starts without the worker loop.** Such a thread holds no worker slot, so
  `Service.shutdown()` does not refuse. If it is inside a scan call while the
  service stops and starts again, it can read a null pointer or leave a scan that
  nobody polls. While the launcher's worker loop runs, a second thread on core 1
  is refused ([details](wifi-scan.md#while-the-network-service-does-not-run)).
- **The first Sleep press can be refused while a worker is busy in a loop.** Seen
  in the emulator, where the second press worked. Not known for a badge
  ([details](launcher.md#stopping-before-format-and-disk-mode)).
- **Starting a scan can stall core 0 for about 2 s, also when a worker on core 1
  starts it.** The scan command waits up to 1 s for the radio chip to take it and
  up to 1 s for the reply, and holds the network lock meanwhile. If the radio is off, the start first takes at least
  270 ms and a firmware download. Read in the source, not measured on a badge
  ([the wait](wifi-scan.md#memory-and-threading), [the power-up](wifi-scan.md#a-start-that-takes-long)).
- **A scan can fail while the badge tries to join a saved network that is out of
  reach.** The join can abort it. The scan then ends as `timeout`, and new ones are
  refused as `busy` for another 32 s ([details](wifi-scan.md#a-join-during-a-scan)).
- **Every scan is refused as `busy` after a boot with C held, until the next reset**,
  and for a short time after each boot and wake, until the network has started
  ([details](wifi-scan.md#while-the-network-service-does-not-run)).
- **One file or listing object used by both cores is not safe.** A read can go
  through a null pointer. Give each core its own ([details](file-access.md#above-the-lock)).
- **Ctrl-C at the console in the middle of a format can leave the old volume
  mounted and read-only**, before anything is erased. For the app volume that
  lasts until a reset ([details](file-access.md#files-that-a-stopped-app-left-open)).
- **A report of a hung network shutdown can be false** if the stop runs in the
  250 ms between a USB disk eject and its reboot. That needs a serial Ctrl-D in
  that window, and costs one console line. A guest's `machine.WDT` that expires
  during a stop is also reported as a hang, with `earlier` set
  ([details](network-native-reference.md#shutdown-watchdog-cover)).
- **Not measured:** a long run or overnight soak, separate SRAM and PSRAM peaks,
  gaps in the radio service, and network selection with both access points in
  range at once. The recovery from a radio chip that stops answering (K08) has run
  with a fake driver only.
- **Out of scope:** hotspot, HTTP server, mDNS, portal, H02, H03, the full image's
  flash deficit, and making the native image the default (N83).
- **The rollback image V1 has no file lock and no fix for the two formats**, by the
  maintainer's decision to leave V1 as it is. Both cores can be in its file systems
  at once ([the fault](file-access.md#the-fault)), and a file that a stopped app
  left open can damage a newly formatted volume
  ([details](file-access.md#files-that-a-stopped-app-left-open)). On an older V1 image,
  `4b10b217`, 5 of 6 soft resets that were sent 4 to 8 s after boot failed. The
  cause is open ([V1 finding](evidence/station-rc1-h01-report.md#v1-finding)).

## Later work

[Full-image qualification](network-full-qualification.md) remains separate.
H02, H03, promotion, inbound TLS and new examples have no jobs in this RC.
Retain the [design](network-design.md) and
[original task matrix](https://github.com/fazekasda/ZenibaOS/blob/a0563040dfed0ce2e5bd2c711b8cf38ec69c7180/docs/network-implementation-plan.md)
for later work.
