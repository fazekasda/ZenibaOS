# Badge and emulator comparison: evidence template (E21)

**This is an empty template. No badge run has been made.** Copy it, fill in the copy after the session from the report of `simrecord.py compare`, and remove this paragraph. [The document of the comparison](../emulator-badge-comparison.md) has the instructions. An emulator run alone fills no result cell.

## Session

| Item | Value |
| --- | --- |
| Date | |
| Board, without its serial number | |
| Commit of the checkout | |
| Package | `tufty2350-netnative` |
| UF2 SHA-256 | |
| Version read from the badge | |
| Flash read back equals the UF2, badge and emulator | |
| Two emulator recordings agree | |
| `simbackup.py check` prints good before the recording | |
| Maintainer's separate yes to flash | |
| `simbackup.py restore` ends with both volumes as before | |
| Steps repeated, and why | |
| Where the buttons A, B, C, UP, DOWN, HOME and RESET are | |
| Measured time at the bench | |

## Results

Result: `agreed`, `same failure`, `different` or `not comparable`, from the report. Screens: the maintainer's judgement.

| Step | What | Result | Screens | Not compared, and why |
| --- | --- | --- | --- | --- |
| SMOKE.1 | First boot on an erased settings volume, the clock, HOME | | | |
| SMOKE.2 | Restart and second boot: what was saved is there | | | |
| USB.1 | USB serial: 256 KiB each way, Ctrl-C stops endless output | | | |
| H4.02a | Format settings volume: two presses of B and C erase nothing | | | |
| H4.02b | Format settings volume: three presses of B | | | |
| H5.02 | Boot apps: clock and minutely | | | |
| H4.03 | H4.03 and H5.11: C held at reset, nothing starts | | | |
| SOFT | EXTRA: a soft reset after a recovery boot | | | |
| H5.03 | Both saved apps start | | | |
| H5.07b | H5.07 with the worker running: delete minutely | | | |
| H5.01 | Copy minutely back to the drive | | | |
| H5.05 | HOME, the clock held | | | |
| H5.06 | Processes stops the worker | | | |
| H5.07 | Files deletes the minutely package | | | |
| H5.08 | Restart: the clock alone | | | |
| H5.09 | H5.09 and H5.10: a clock cut in half | | | |
| H5.12 | H5.12 and H5.13: the clock repaired | | | |
| H8.3 | The computer formats the drive | | | |
| H8.4 | Café, CLOCK and a malformed wifi.json | | | |
| H8.6 | A wifi.json with an unknown field | | | |
| H8.2 | The cable pulled during a copy, then the copy made again | | | |
| PAIR | Two apps that load at the same time, one on each core | | | |
| H8.1 | Power cut during selection saves | | | |

## Differences and same failures

For each: both values, the cause, and one of: a limit that the emulator's README names, a fault of the model with its fix, a fault of the firmware with its issue.

| Step | Badge | Emulator | Cause | Kind |
| --- | --- | --- | --- | --- |
| | | | | |

## Extra parts for the badge only

These are no steps of the comparison and count in none of its results. [The document](../emulator-badge-comparison.md#extra-parts-for-the-badge-only) says what to expect. Fill in only what a person saw on the badge. An emulator run fills no cell. Write no names of networks.

| Part | Fix in the image | Result: as expected, not as expected or not run |
| --- | --- | --- |
| X1 | #347 | |
| X2 | #364, the file lock: commit | |
| X3 | The fix that stops the apps before the format: PR and commit | |

| Before the parts | |
| --- | --- |
| Name of this session's log, which is not published | |
| `simextra.py apps`: the backup is good and the drive is this badge's | |
| Maintainer's separate yes to delete everything on the drive | |

| X1, scan | First try | Tries | Busy | Other | Slowest call | Last line |
| --- | --- | --- | --- | --- | --- | --- |
| App at boot | | | | | | |
| App after Sleep | | | | | | |
| Worker at boot | | | | | | |
| Worker after Sleep | | | | | | |

| X1, Wi-Fi page | Seen |
| --- | --- |
| First list came, number of networks | |
| Second list after B, number of networks | |

Write "early refusal not shown" where the first try was accepted.

| X2, HOME pressed | First time: loaded, reads, verdict of the log | Second time: the same |
| --- | --- | --- |
| Not at all | | Not planned |
| At once | | |
| At 1 | | |
| At 3 | | |
| At 5 | | |
| Again and again, how often | | |
| Runs repeated, and why | | |

| X3 | Seen |
| --- | --- |
| Maintainer's separate yes to erase the settings | |
| The worker ran before the format | |
| Format finished, 1: what the screen said after the third B | |
| The worker's slot in Processes after it | |
| Format finished, 2: Load test started by itself after RESET | |
| Worker stopped first: the line of `simextra.py log`, with its time | |

## Limits of this comparison

One badge, one image, one run of each step. An agreed step says that the console and the saved data were the same in this run. It passes no step of the [hardware validation plan](../v1-hardware-validation.md) by itself.
