# Badge emulator

[rp2350sim](https://github.com/akhenakh/rp2350sim) is an RP2350 emulator written
in Go. This folder builds it at commit
`1caf8014d22ab30d4ee0a10a3b568c9fd20d7938` with the patches in `patches/`, each
of which fixes a register the firmware depends on and adds a test for it. The
emulator does not have the Tufty board yet. No firmware image depends on it.

```bash
nix build .#sim                        # result/bin/rp2350sim
nix build .#checks.x86_64-linux.sim-tests
cat result/test-log.txt
```

## Refresh a patch

1. Clone rp2350sim outside this repository and check out the pinned commit.
2. Apply the patches with `git am /path/to/tools/sim/patches/*.patch`.
3. Change the commit, with its test (`git commit --fixup`, then
   `git rebase --autosquash`).
4. Write the patches again with
   `git format-patch --zero-commit --no-signature 1caf8014` and copy them over
   the old ones. Keep the file names and the
   `From: ZenibaOS <noreply@zenibaos.invalid>` header.
5. Run the tests.

To move to a newer upstream commit, change `rev`, `hash`, `version` and, if the
Go modules changed, `vendorHash` in `default.nix`.

rp2350sim is third-party code. Run it outside Nix only in a sandbox without
network access.

## Licence and upstream

rp2350sim is under Apache-2.0, and the package installs its `LICENSE`. The
patches in this folder change its source and are offered under the same
licence. Nothing has been reported or sent to the rp2350sim author.
