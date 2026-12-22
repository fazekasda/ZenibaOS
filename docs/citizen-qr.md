# Citizen QR codes

[`apps/citizen/cqr.py`](../apps/citizen/cqr.py) draws a QR code from a string on the badge, offline. It is a package module for the citizen badge app and imports nothing, so any foreground app can carry a copy.

No badge has run it. The results below come from host builds of the pinned MicroPython.

## Using it

```python
import _zeniba_board as b
import cqr

if not cqr.draw(b, "https://github.com/example-citizen"):
    b.text(4, 50, "LINK TOO LONG", 1, 0xFFFF)
b.present()
```

`draw(board, payload)` paints the 120 x 120 square at the left edge, x 0 to 119, and leaves the 40 columns to its right alone. The caller presents.

It returns `True` when the code is drawn. It returns `False`, with nothing drawn, for anything other than a nonempty `str` of 1 to 152 ASCII characters. It never shortens or rewrites a payload. An error from the board, such as the `OSError` for a stuck display, and a `MemoryError` reach the caller. After one of those the square may be partly drawn.

Nothing is kept between calls. After `EV_RESUMED`, draw again.

## Limits

The symbol uses error correction level M and byte mode. With N modules per side, each module is floor(120 / (N + 8)) logical pixels, which leaves at least the four-module quiet zone on every side. The panel shows each logical pixel as 2 x 2.

| Version | Modules | Longest payload, bytes | Logical pixels per module |
| --- | --- | --- | --- |
| 1 | 21 | 14 | 4 |
| 2 | 25 | 26 | 3 |
| 3 | 29 | 42 | 3 |
| 4 | 33 | 62 | 2 |
| 5 | 37 | 84 | 2 |
| 6 | 41 | 106 | 2 |
| 7 | 45 | 122 | 2 |
| 8 | 49 | 152 | 2 |

Version 9 has 53 modules and would get one pixel each, so a payload over 152 bytes is refused. Keep a link to 42 bytes for three-pixel modules. A Signal share link with a 64-character fragment is 86 bytes and gets two.

Non-ASCII text is refused because a byte-mode symbol without a character set marker does not say which one it uses, and scanners guess. Percent-encode such characters in a link. The digits and capitals modes are not used, so a payload of digits gets a larger symbol than it could have.

## How it works

The encoder is written for this project from ISO/IEC 18004 and is under the project's [Apache License 2.0](../LICENSE). It contains no third-party code, so the package needs no further notice.

The whole symbol is one long integer. The Reed-Solomon division, the eight masks and their penalty scores are shifts and bitwise operations on it, which run in the VM's C code. The mask is the one with the lowest penalty, and the lowest number on a tie. Rule 3 of the penalty counts a finder-like pattern once when four light modules are on either side of it, and counts the area outside the symbol as light. Another encoder can read that rule differently and pick another mask. Both symbols are valid.

## Tests

```sh
nix build -L .#checks.x86_64-linux.citizen-qr-vm-tests .#checks.x86_64-linux.citizen-qr-shell-tests
```

Both are part of `nix flake check` and of CI. `tests/citizen/test_qr.nix` defines them as `vm` and `shell`, and also builds on its own with `nix build --impure -L -f tests/citizen/test_qr.nix vm shell`.

`vm` runs `cqr.py` from source on two builds of the pinned MicroPython.

- **The unix port** draws every payload length from 1 to 152 bytes and ten links shaped like the services' own. ZXing-C++ and ZBar each read every framebuffer, at the panel's 2 x 2 scale, and must return the exact bytes. The test also checks the quiet zone, the module size and that the other 40 columns are untouched. It compares each symbol with libqrencode after removing the mask from both, and compares the chosen mask with a slow second implementation of the penalty rules.
- **A Cortex-M33 build in QEMU** has 32-bit objects, the 32-byte heap blocks and the no-scan option of the badge's firmware. It draws the longest payload of each version. The emulator counts instructions, so the figures repeat exactly.

`shell` installs a package with `cqr.py` under the V1 shell of the [launcher](launcher.md) fixtures. The package imports the module through the loader, draws, refuses a long link, is held by Home and draws again on resume. Three planted defects must fail it.

### Measured in the emulator

| Payload, bytes | `fill()` calls | Million instructions | Heap allocated, bytes |
| --- | --- | --- | --- |
| 14 | 121 | 5.9 | 298,208 |
| 42 | 223 | 9.2 | 459,840 |
| 84 | 366 | 12.6 | 620,544 |
| 152 | 607 | 19.3 | 936,032 |

- Compiling and loading the module from source takes 11.1 million instructions and leaves 6,496 bytes in use.
- A draw holds nothing afterwards. Twenty draws leave the heap at the same size.
- The largest symbol still draws with 16,736 bytes of heap free, by collecting more often.

At 250 MHz and one instruction per cycle, 19.3 million instructions take 77 ms. The badge will need longer: its heap is in PSRAM and its code in flash, and the emulator models neither. The badge has 8 MB of heap, so about one large draw in eight would also trigger a collection. A collection took 6 to 12 ms on the badge ([process manager](process-manager.md)).

`draw()` is one uninterrupted call. The input interrupts record a press during it, and the shell acts on it when the callback returns. Home can therefore be late by the length of one draw. Draw once per screen and not from a repeating timer.

## Still to measure on a badge

1. The time of `cqr.draw()` for a 42-byte and a 152-byte payload, and for the longest link in use, with and without a collection.
2. The delay from a Home press during a 152-byte draw to the launcher's frame.
3. Heap use after repeated draws with the whole app loaded.
4. Scans with an Android phone and an iPhone at 20 to 40 cm, in dim and bright light and off-axis, for one symbol of each module size. Two-pixel modules are the ones in doubt. If they do not scan, set `MIN_SCALE = 3` in `cqr.py`, which lowers the limit to 42 bytes.
