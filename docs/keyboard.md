# On-screen keyboard (SET02)

[`zeniba_keyboard.py`](../experiment/setup/zeniba_keyboard.py) lets the wearer type short text with the five buttons: a network name, a Wi-Fi key, a badge name. It is a library for shell screens. It adds no launcher row, no extension and no network code. The [Wi-Fi page](wifi-settings.md) (SET06) is its first user and freezes it into the U03 image and the candidate. The [Profile page](profile.md) (SET08) uses it for the wearer's name, organization, contact and device name.

No badge has shown it. Everything below comes from the host fixture and the preview, which use the shell, `zeniba_ui` and the badge's C font.

## Keys

| Button | Action |
| --- | --- |
| UP / DOWN | Previous or next row. Both wrap: UP on the top row goes to the action row. |
| A / C | Left or right in the row. Both wrap. |
| B | Press the key under the cursor. |
| HOME | Leave. With nothing typed or deleted it leaves at once. Otherwise it asks first. |

A vertical move keeps its column: from `m`, DOWN three times reaches Done and a fourth returns to `m`. Rows of different lengths take the key nearest that column.

The keyboard reads presses only. Every `key()` call is one press event, and it needs no held-button API. A mask with several bits is handled as UP, DOWN, A, C and then B. HOME in a mask is handled alone.

`Keyboard.repeat` is `UP | DOWN | A | C` (`0x17`), the mask for the SET00 shell's `screen.repeat` (in the [launcher notes](launcher.md) once SET00 lands). Only navigation repeats. B and HOME never do, so each typed character, each Bksp, Done and HOME is a separate press. A screen that wraps a keyboard forwards the mask while the keyboard is in front, and returns 0 once it has finished (see [Using it](#using-it)). A repeated call, marked by `sh.repeating`, moves the cursor as a press would. On the discard confirmation, repeated calls are ignored, so a navigation button held into the confirmation cannot close it. Only a fresh press answers it.

## Layout

The 160 x 120 frame, 26 columns of 6 pixels:

| Rows | Part |
| --- | --- |
| 0-11 | Masthead: the title, and `typed/limit` on the right |
| 13-22 | The field: the text and a cursor. A longer text shows `<` and its end. A hidden text shows one `*` per character. |
| 25-67 | Three rows of 13 character keys, 12 pixels each, then the action row: Space, Bksp, the page key, Show or Hide for a secret, Done |
| 70-78 | The page and `^v ROW` |
| 90-107 | Feedback: the validator's reason in grey, "Ready: Done accepts." in cyan, or a coral band after a refused press |
| 109-119 | Key strip: `A <`, `B` and what it does on the selected key (TYPE, DEL, PAGE, SHOW, DONE), `C >`, `HOME EXIT` |

The page key steps through three pages and is labelled with the next one:

| Page | Rows |
| --- | --- |
| `abc` | `abcdefghijklm`, `nopqrstuvwxyz`, `0123456789-_.` |
| `ABC` | `ABCDEFGHIJKLM`, `NOPQRSTUVWXYZ`, `0123456789-_.` |
| `#+=` | ``!"#$%&'()*+,-``, `./:;<=>?@[\]^`, ``_`{|}~`` |

Together with Space they hold all 95 printable ASCII characters. From the start position any character takes at most 10 presses to reach, and typing all 95 in order takes 244 presses. Done is drawn as an outline while the validator refuses the text.

The discard confirmation has a coral masthead, names the field and the number of characters, never the text, and has `A KEEP`, `B DISCARD` and `C KEEP`. B discards. A, C, UP, DOWN and HOME return to the text.

## The font

The keyboard needs lower case that does not read as upper case. [`clockface.c`](../experiment/board-services/src/clockface.c) therefore has its own glyph for each of the 26 lower case letters. They used to draw as capitals. The x-height is five rows on the capitals' baseline. The 5 x 7 cell has no row below the baseline, so `g`, `p`, `q` and `y` draw a short bowl with the tail ending on the baseline. Every screen that draws lower case text now shows it in lower case. The board-services host test checks that all 95 printable characters have different glyphs, that each lower case letter differs from its capital in at least four pixels, and that the x-height letters leave the top row empty.

## Using it

```python
import zeniba_keyboard as zk
import zeniba_wifi


class WifiScreen:
    def __init__(self):
        self.kb = None

    @property
    def repeat(self):
        # SET00 repeats held A, C, UP and DOWN while the keyboard is in front.
        kb = self.kb
        active = kb is not None and kb.state in (zk.EDITING, zk.CONFIRM)
        return kb.repeat if active else 0

    def edit_key(self, sh):
        self.kb = zk.wifi_key(done=self.saved, cancel=self.back)
        sh.open_screen("wifi")

    def draw(self, sh):
        self.kb.draw(sh)

    def key(self, sh, keys):
        self.kb.key(sh, keys)

    def saved(self, sh, text):
        # Hand the key straight to its store. Do not log, keep or draw it.
        zeniba_wifi.save(self.ssid, text)
        sh.open_launcher("Saved.", good=True)

    def back(self, sh):
        sh.open_launcher("")


# in attach(): sh.add_screen("wifi", screen)
```

A `Keyboard` has the shell's screen methods and the `repeat` attribute, so `sh.add_screen(mode, kb)` also works when one keyboard is enough. Make a new `Keyboard` for each edit.

### `Keyboard(title, value="", limit=32, secret=False, validate=None, limit_for=None, done=None, cancel=None)`

| Argument | Meaning |
| --- | --- |
| `title` | The masthead, and the field's name on the discard confirmation |
| `value` | The text to start from. It must be printable ASCII of at most `limit` characters, and of at most `limit_for(value)` when that is given, or `ValueError` is raised. The message does not quote the value. A name the keyboard cannot type, such as a UTF-8 SSID, cannot be edited here. Pass `""` for it. |
| `limit` | The most characters the buffer holds |
| `limit_for(text)` | A tighter limit for a candidate text. A character is typed only if the result is no longer than `limit_for(result)`. The counter shows `limit_for(current text)`. |
| `secret` | Starts hidden and adds Show/Hide |
| `validate(text)` | `None` when Done may accept the text, otherwise a reason of at most two 26-column lines. It must not quote the text. |
| `done(sh, text)` | Called once when Done accepts the text. The keyboard has zeroed its buffer by then. |
| `cancel(sh)` | Called once when the wearer leaves without Done |

| Member | Meaning |
| --- | --- |
| `draw(sh)` | Draws the frame through `sh.fill()`, `sh.text()` and `zeniba_ui`, then `sh.present()` |
| `key(sh, keys)` | One press, a mask with the shell's bits: DOWN `0x01`, UP `0x02`, C `0x04`, B `0x08`, A `0x10`, HOME `0x20`. Returns `state`. After `DONE` or `CANCELLED` presses do nothing. |
| `repeat` | `UP \| DOWN \| A \| C`, for SET00's `screen.repeat`. Forward it from a wrapping screen. |
| `state` | `EDITING`, `CONFIRM`, `DONE` or `CANCELLED` |
| `len(kb)` | The number of characters typed |
| `wipe()` | Zeroes the buffer. Call it if you drop a keyboard before it finishes. |
| `at()`, `page`, `row`, `col`, `hidden` | The cursor and the view, for tests and for a caller's own hints |

### Presets

| Call | Limit | Hidden | Done accepts |
| --- | --- | --- | --- |
| `wifi_key(title="Wi-Fi key", value="", done, cancel)` | 63, or 64 while every character is a hex digit | Yes | Empty (an open network), 8-63 printable characters, or 64 hex digits |
| `ssid(title="Network name", value="", done, cancel)` | 32 | No | 1-32 printable characters |
| `name(title="Name", value="", limit=26, done, cancel)` | `limit` | No | Anything that is not blank |

`wpa2_problem()`, `wpa2_limit()`, `ssid_problem()` and `name_problem()` are the validators and limit behind them. The WPA2 and SSID rules match [`zeniba_wifi`](network-config.md): the fixture runs both on the same samples, so the keyboard does not accept a key or name that `zeniba_wifi.save()` refuses. For the Wi-Fi key the counter shows 64 while the key could still be a raw PSK, and a 64th character that would make it neither a passphrase nor hex is refused with "Limit: 63 characters." The message gives the limit of the text the character would have made, so after 63 hex digits it says 63, not 64. `wifi_key(value=...)` refuses a start key that breaks the same rule, such as 64 characters that are not all hex.

### Secrets

- A secret starts hidden. While hidden, the frame draws one `*` per character and never the text, and `repr(kb)` shows the title and the length only.
- The text lives in one `bytearray` sized to `limit`. Done, discard and `wipe()` zero it. Done passes `done()` a `str` copy. The validator and `limit_for` also see `str` copies, made on each press and each frame. MicroPython cannot zero those copies, so they stay in the heap until it reuses the memory.
- The module never logs or prints and raises no exception that holds the text. Keep it that way in `done()`: the shell logs the `repr()` of an exception raised by a screen.

## Tests

`nix build .#checks.x86_64-linux.setup-host-tests` runs [`keyboard.py`](../experiment/setup/test/keyboard.py) on the U01 shell fixtures' unix port after U03's own fixture. Each case boots the shell, opens a keyboard as a shell screen and drives it with button presses through the board stand-in:

- **Layout.** Every page, a hidden and a shown key, a name longer than the field, a refused Done, a ready name, the limit and the discard confirmation. Each frame passes the UI01 console rules: it starts with a full clear, stays inside the panel, has no text over text or across the edge of its background, uses printable ASCII only, and keeps text at a contrast of 4.5 to 1 or more. In addition, no text is wider than 26 columns. The strip, the counter, the page labels and the dim Done are checked.
- **Navigation.** Both wraps. The repeat mask is exactly `0x17` and the wrapper forwards it. B and HOME are not repeated. A held C (a press and 12 repeats) and a held DOWN (a press and 3 repeats) go once round. The column is kept through the action row, masks with several bits work, and separate B presses on Bksp delete to empty.
- **Reachability.** A search over the moves and the page key reaches every printable character and every action key. All 95 printable characters are then typed in order with real presses and come back from Done unchanged.
- **Validation.** The WPA2 and SSID rules agree with `zeniba_wifi.valid_key()` and `valid_ssid()` on 21 samples. 7 characters are refused and 8 accepted. A non-hex 64th character is refused, also after 63 hex digits, with "Limit: 63 characters." A 64th hex digit is accepted and a 65th is refused. A start key over its own limit is refused. An empty key is accepted, a 33rd SSID character is refused, a blank name is refused, and a bad start value raises without quoting it.
- **Redaction.** A synthetic key is typed hidden. No frame draws any three of its characters together, nor the key itself. Neither `repr()`, the shell's log nor its events hold it. Done hands it over and leaves the buffer zeroed.
- **Cancellation.** HOME with nothing typed cancels at once. After typing it asks, and A, C, UP, DOWN and HOME keep the text. Repeated A, C, UP and DOWN leave the confirmation open. B discards, calls `cancel` once and zeroes the buffer, and later presses do nothing.

[`keyboard_mutants.py`](../experiment/setup/test/keyboard_mutants.py) has 26 mutants. Each must fail the check that names its fault.

```
nix build .#keyboard-preview
```

writes the frames as 320 x 240 PNG files and `contact-sheet.png`, through the badge's `clockface.c` and `frame.c` as `ui-preview` does ([console design](console-design.md#pictures-without-a-badge)). It is not a check.

## On a badge

Not run. With the [V1 bench procedure](v1-bench.md), on the Wi-Fi page's Hidden network and password keyboards:

1. Read every lower case letter at arm's length at the boot backlight. Check that `g q y`, `l 1 I |`, `o 0 O` and `c C`, `s S`, `v V`, `w W`, `x X`, `z Z` are easy to tell apart.
2. Type a 20-character mixed key and time it. Count presses against the host figure.
3. On an image with SET00, hold C and DOWN on the keyboard and check that the cursor follows without skipping. Hold B and check that it types one character. Hold DOWN into the discard confirmation and check that it stays open.
4. Press HOME after typing and check that only B discards.
