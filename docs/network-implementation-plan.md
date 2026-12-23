# Tufty 2350 native networking release candidate

Build one **station-mode RC** using the existing `tufty2350-netnative` target.
The [project brief](project-brief.md) requires saved Wi-Fi, outbound verified
HTTPS and an independent worker that survives foreground changes. Keep V1
as the default and rollback image. The RC makes no hotspot, server or
general socket compatibility claim.

## Starting point

The current image is a proof of concept, built from commit `a7f2639` on 23
December 2026. It is the image tested on 22 December (`0813df3`, PR #196) plus
the fix for the fault that test found. The fixed image has not run on a badge.

- N45 and N46 merged production service wiring, image inspection and
  [host parity checks](../experiment/netnative/README.md). Station candidates
  and open-branch instructions from before those merges are obsolete.
- N81 audits a separate full-feature image. Its reported 142,588-byte
  reserve deficit does not establish a deficit in the station image.
  The station build keeps 336,932 bytes free, 9,252 above the reserve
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

The image is frozen at `a7f2639`. To reproduce it, use a clean checkout of
that commit and record its SHA.
Run the locked builds and checks on x86_64 Linux. The explicit native build
keeps the candidate separate from the default V1 output.

```sh
git rev-parse HEAD
nix build
nix build .#tufty2350-netnative --out-link result-native
nix build --no-link \
  .#checks.x86_64-linux.tufty2350-netnative \
  .#checks.x86_64-linux.tufty2350-netnative-service-link \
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

The frozen image is `tufty2350-netnative`, UF2 SHA-256
`cd5d47c3e2d81605049fc6c4c1d2f723be6670e3cbe85ad213430454f018536b`.
V1 stays the default and the rollback image, UF2 SHA-256
`4b10b217c03ac8934a3f2bb691ad135f87fbf753d521f879d62803f2a8f1deeb`.
The release will be the source tag `station-rc1`. It has not been pushed. No UF2 is published, because
PicoVector has no license. Build the image with the commands above and
compare its digest.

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
retail badge and the [known limits](evidence/station-rc1-h01-report.md#known-limits)
of this RC. H01 is open on
the proof-of-concept image.

[Full-image qualification](network-full-qualification.md) remains separate.
H02, H03, promotion, inbound TLS and new examples have no jobs in this RC.
Retain the [design](network-design.md) and
[original task matrix](https://github.com/fazekasda/ZenibaOS/blob/a0563040dfed0ce2e5bd2c711b8cf38ec69c7180/docs/network-implementation-plan.md)
for later work.
