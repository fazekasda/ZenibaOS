# Automated launcher resume on retail Tufty 2350

On 14 December 2026 a Linux host ran three automated Home and resume cycles on a retail Pimoroni Tufty 2350. The installed defaults were Clock and an independent Minutely worker. The test used the badge's existing apps and network configuration.

The candidate UF2 SHA-256 was `4b10b217c03ac8934a3f2bb691ad135f87fbf753d521f879d62803f2a8f1deeb`. The launcher source SHA-256 was `bc3ee58a731aa975dc1e66de2b6c61f4b47f3292abe204c189500c856a18d973`. The build combined launcher source from `f990794` with the default candidate build from `10704da` before integration. The image audit passed all 58 checks.

## Procedure and result

The host read all 3,326 storage sectors of 4,096 bytes each through `rp2.Flash()`. The initial serial capture dropped data. The host reread the affected range and verified the reconstructed backup against SHA-256 calculated on the device. It verified that digest again before entering the boot ROM, matched the USB serial in both modes, copied the audited UF2 and waited for the candidate serial device to return.

The automated test used `mpremote run` with the shell setup from [badgecode.py](../../tools/hwbench/badgecode.py) and the following body. Home must hold the foreground and change its launcher action to RESUME. Selecting that row must restore app mode and preserve both generations.

```python
run(5000)
fg,wk=z.occupant(0),z.occupant(1)
assert fg and wk and sh.mode=='app'
for i in range(3):
    z.press_home()
    assert run(3000,lambda: sh.mode=='launcher')
    assert sh.procs[0].held
    for j,item in enumerate(sh.items):
        if item.pkg and item.pkg.id==sh.procs[0].pkg_id:
            sh.sel=j
            break
    else:
        raise ValueError('missing row')
    assert ('A','RESUME') in sh.launcher_keys(item)
    sh.launcher_key(zeniba_shell.A)
    run(1200)
    assert sh.mode=='app' and not sh.procs[0].held
    assert (fg,wk)==(z.occupant(0),z.occupant(1))
    print('RESUME PASS',i,fg,wk)
print('SMOKE PASS')
```

The boot log showed Minutely spawning first, then Clock launching. The test reported:

```text
RESUME PASS 0 1 1
RESUME PASS 1 1 1
RESUME PASS 2 1 1
SMOKE PASS
```

The host reset the badge and verified that the complete public and private storage digest still matched the backup. It then reset into normal operation. This test injected Home through the supervisor and A through the launcher. Physical button timing, panel response and the USB endpoint override were outside this run.
