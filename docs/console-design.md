# Console design of the firmware screens (UI01)

UI01 redraws every screen the firmware shows, and the bundled clock, as one 1990s DOS and BBS console. Keys, actions, boot order, recovery and the confirmation rules are unchanged. The drawing calls are the same two the shell used before, `_zeniba_board.fill()` and `text()`, and the font is the same 5 x 7 one. Since SET02 it draws lower case letters as their own glyphs instead of as capitals ([keyboard notes](keyboard.md#the-font)).

No badge has shown these screens. The layout is checked on the host, and the pictures come from the same C code the badge runs. [On a badge](#on-a-badge) lists what only the panel can answer.

## What it takes from where

- [Norton Commander](https://en.wikipedia.org/wiki/Norton_Commander): the dark blue ground, the inverse bar across the whole row, and the key strip at the bottom that names only what a key does here.
- [Renegade's "waiting for caller" screen](https://commons.wikimedia.org/wiki/File:Renegade_BBS_Waiting_for_Caller_(WFC)_screen.png): status in fixed places, so the eye learns where to look.
- [The Mistigris artpacks](https://museum.eecs.yorku.ca/mistigris_art): block lettering in a few flat colours. The stepped Z in the title bar, with its offset cyan and amber, is our own take on that.

The mark, the layout and the disk picture were drawn for ZenibaOS from rectangles. Nothing was copied from the references.

## Layout

The framebuffer is 160 x 120. The panel shows each pixel as 2 x 2. A character cell is 6 pixels wide, so 26 fit between the 2 pixel margins.

| Rows | Part | Content |
| --- | --- | --- |
| 0-11 | Title bar | The mark, the screen's name, and on the right a position (`3/18`) or the press count |
| 13-20 | Status line | Worker and network, a path and page, or the field being edited |
| 22-91 | List | Seven rows of 10 pixels, each with a 9 pixel focus bar |
| 93-107 | Detail | Two lines about the selected row |
| 109-119 | Key strip | A cap per button with its action |

Some screens need to spend the rows differently:

- A message is a band of one to three lines that ends where the detail starts. The list gives up rows for it and scrolls, so the selected row and its detail both stay visible. Boot reasons do the same from the top of the list. A normal Home press adds no line: the title says "ZenibaOS Home".
- Recovery puts the volume states above its menu and has no detail lines.
- USB disk mode has two key strips, because `HOME+RESET` is too wide to share one.

The selected row has three signs: the bar, the inverted text and a `>`. Errors are dark text on a coral band, results are light text on blue. The code that did the work says which one it is, in a flag beside the text; no screen guesses from the words. Amber is the reason a screen opened. A key that the shell would refuse now has a dim cap, such as `B BUSY` while a worker holds the slot. The lines above the key strip say only what the strip does not. Text that does not fit ends in `..`, and the full name or reason is below the list or on the next screen where there is room. A delete target or a saved boot app that is still too long keeps its start and its end around `<...>`. Characters outside printable ASCII draw as `?`, one cell each.

The two confirmations, erase and delete, have a coral title bar and the target in double size. Recovery and USB disk mode have an amber one. Each erase press fills one of three boxes.

Screen off and Sleep still draw a plain black frame. The worker draws nothing.

## Colours

| Name | Asked for | RGB565 | Used for |
| --- | --- | --- | --- |
| `CANVAS` | `#060E24` | `0x0064` | Background, text on bright bars |
| `PANEL` | `#142F63` | `0x116C` | Title bar, key strip, result band |
| `RULE` | `#285490` | `0x2AB2` | Separators, dim caps |
| `TEXT` | `#F1F7FF` | `0xF7BF` | Primary text |
| `SOFT` | `#A7BFE5` | `0xA5FC` | Secondary text |
| `FOCUS` | `#46F5EE` | `0x47BD` | Focus bar, values |
| `KEY` | `#FFD05A` | `0xFE8B` | Key caps, attention |
| `DANGER` | `#FF756B` | `0xFBAD` | Errors, destructive actions |

## Drawing a screen

[`zeniba_ui.py`](../experiment/launcher/zeniba_ui.py) holds the geometry, the colours and the parts. It is frozen into the U01 image beside the shell because recovery and USB disk mode use it. It imports nothing, keeps no state, and never presents a frame. The functions that draw take the shell first:

```python
import zeniba_ui as ui

def draw(self, sh):
    ui.screen(sh, "MY SCREEN", ui.position(self.sel, len(self.rows)))
    ui.status(sh, "Left", "Right")
    self.top = ui.window(self.sel, self.top, len(self.rows), 7)
    for i, name in enumerate(self.rows[self.top:self.top + 7]):
        ui.row(sh, ui.BODY_Y + i * ui.ROW, name, "FG", self.top + i == self.sel)
    ui.message(sh, self.message, good=self.ok)
    ui.keys(sh, (("A", "OPEN"), ("B", "STOP", False), ("C", "BACK")))
    sh.present()
```

The strip is not clipped. The console fixture fails if one leaves the panel. Apps should not import this module, which is not part of the app API; the clock has its own copy of the colours and the mark.

The redraw adds 4,132 bytes to the U01 image and 6,068 bytes to the V1 candidate, which leaves 507,804 bytes of the firmware partition free. Static SRAM is unchanged.

## Pictures without a badge

```sh
nix build .#ui-preview
```

`result/` then has one 320 x 240 PNG per screen, which is the panel at its own resolution, and `contact-sheet.png` with the main ones. No screen is drawn by hand for this:

1. [`console.py`](../experiment/candidate/test/console.py) runs the shell on the MicroPython unix port with the board stand-in, reaches each screen with button presses, and prints the `fill()` and `text()` calls of each presented frame. `result/shots` is that list.
2. [`replay.c`](../experiment/candidate/preview/replay.c) runs the calls through the badge's `clockface.c`, which has the font and the fill, and `frame.c`, which doubles the pixels and swaps the bytes for the panel.
3. [`sheet.py`](../experiment/candidate/preview/sheet.py) writes the PNG files.

The pictures show geometry and RGB565 values. They do not show the panel's contrast, its viewing angle or its backlight. The preview is a package and not a check, so `nix flake check` does not build it.

## Checks

`nix build .#checks.x86_64-linux.candidate-host-tests` runs `console.py` as a fixture. For every screen it opens it checks the calls of the presented frame:

- the frame starts with a full clear, and nothing is drawn outside the panel;
- no text overlaps other text, is painted over, or crosses the edge of its background;
- every character is printable ASCII, and text has a contrast of at least 4.5 to 1 against what is behind it;
- a list has exactly one focus bar, over the full width, and only that row starts with `>`.

It also checks the key strips against what the keys do, the target and the press count of both confirmations, names of 51 bytes and of 250 characters, the largest instance numbers, long errors, the colour of every format, RTC and save result, a full list, every state of the Settings menu and its Display page, and that the dark screens are one black fill. [`console_mutants.py`](../experiment/candidate/test/console_mutants.py) has 25 mutants, and each must fail the check that names its fault.

```
304 checks
console: ok
mutants: 25 passed of 25
console host tests: ok
```

## On a badge

Not run. Do these with the [V1 bench procedure](v1-bench.md), and record them as their own evidence.

1. Read the launcher, a detail line and the key strip at arm's length, at the boot backlight of 128 and at the lowest one the badge lights.
2. Check that cyan, amber and coral are easy to tell apart, also from the side, and that the secondary blue text is readable on the dark ground.
3. Look at the title bar and the panel's edges. The outer 2 pixels carry no text, but a case could cover them.
4. Install the clock and read `HH:MM` from three metres. Check that the seconds bar advances once a second and that the redraw does not flicker.
5. Press DOWN through a long list and look for tearing. A frame has more fills than before; nobody has timed one.
6. Open both erase confirmations and a delete. Cancel each and check that nothing changed. Press B once and twice and look at the boxes.
7. Start with C held, and enter USB disk mode. Photograph both. These must work without any extension.
