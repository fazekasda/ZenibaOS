# Launcher icons (GH01)

The icons of the [graphical Home plan](graphical-launcher-plan.md): 24 x 24 pixels of palette indices. This task draws them, defines the file a package may ship and gives the launcher a loader and a renderer. It changes no screen. The list launcher does not import the module, and the grid that does is the plan's next step.

No badge has shown these icons. The pictures were checked on the host only, and colour and legibility on the panel are open.

## The file, `assets/icon.bin`

296 bytes, exactly:

| Bytes | Content |
| --- | --- |
| 0-3 | `ZICN` |
| 4 | Format version, 1 |
| 5, 6 | Width and height, 24 and 24 |
| 7 | Bits per pixel, 4 |
| 8-295 | 288 bytes of pixels, row by row from the top left, the left pixel of a pair in the high nibble |

A pixel is an index into the firmware's palette. Index 0 is transparent.

| Index | Colour | Index | Colour |
| --- | --- | --- | --- |
| 1 | `#DFEED5` cream | 9 | `#4A7BD0` blue |
| 2 | `#75B54B` green | 10 | `#A56BD8` purple |
| 3 | `#FAB93E` amber | 11 | `#F08030` orange |
| 4 | `#031202` dark, the plan's Home ground | 12 | `#FFE45A` yellow |
| 5 | `#2E5E28` deep green | 13 | `#8A9A84` mid grey |
| 6 | `#FFFFFF` white | 14 | `#4A5A46` dim grey |
| 7 | `#FF756B` coral | 15 | `#000000` black |
| 8 | `#46F5EE` cyan | | |

The panel shows the nearest RGB565 value below each colour (`PALETTE` in the module).

## Making one

```sh
nix develop -c python3 tools/launcher_icons/icon.py convert icon.png apps/myapp/assets/icon.bin
```

The PNG must be 24 x 24, not interlaced, in 8-bit grey, grey with alpha, RGB or RGBA, or a grey or palette image of 1, 2, 4 or 8 bits. A pixel with alpha under 128 becomes transparent. Every other pixel takes the nearest colour of the table, so draw with those colours to get exactly what you drew. The converter uses only the Python standard library of the locked shell, and the same pixels always give the same file.

Put the file in the app's folder and copy the folder to the badge as usual ([packages](packages.md)). Discovery and launching never read it.

## The repository's icons

[`art.py`](../tools/launcher_icons/art.py) holds every drawing as 24 rows of 24 characters. `icon.py build` writes from it:

- the frozen art in [`zeniba_icons.py`](../experiment/launcher/zeniba_icons.py): the seven firmware rows (Processes, Settings, Files, Screen off, Sleep, USB disk mode, Storage and recovery), the generic foreground, worker and combined icons, and the warning mark;
- `assets/icon.bin` of the four apps in `apps/`: Model Citizens, Clock, CTF Controls and Minutely.

`icon.py build --check` fails when a committed file differs from the drawing. A single-file Clock install, `apps/clock/main.py` alone, stays a valid package and gets the generic icon.

## For the launcher

```python
import zeniba_icons as icons

icon = icons.package(pkg)      # a zeniba_packages.Package; never None
icon = icons.system(900)       # a firmware row, by the order it gave add_row()
mark = icons.warning()         # corner mark for an unusable entry
icons.draw(sh, icon, x, y)     # top left of the 24 x 24 cell
if pkg.problem is not None:
    icons.draw(sh, mark, x, y)
```

| Call | Result |
| --- | --- |
| `load(pkg)` | The package's own `Icon`, or `None`. Reads the volume. |
| `package(pkg)` | `load(pkg)`, else `generic(pkg.kind())`. Reads the volume. |
| `generic(kind)` | `"foreground"`, `"worker"` or `"combined"`; anything else is drawn as foreground |
| `system(order)` | The rows in `SYSTEM`: 100 Processes, 200 Settings, 220 Files, 300 Screen off, 310 Sleep, 900 USB disk mode, 910 Storage and recovery. An unknown order gets the generic foreground icon. |
| `warning()` | A mark in the bottom right corner, transparent elsewhere |
| `decode(data)` | An `Icon` from the 296 bytes, or `None` |
| `draw(sh, icon, x, y)` | One `sh.fill()` per horizontal run of opaque pixels |

Rules for the caller:

- Call `package()` when a page is built, for the visible entries only. Keep the `Icon` objects, and drop them on a rescan. `draw()` and `system()` read no file, so a redraw, recovery and USB disk mode need no volume.
- `draw()` paints only the opaque pixels. Clear or fill the cell first.
- A missing or broken icon says nothing about the app. Decide whether an entry is unusable from the package, and keep the action text independent of the picture. The mark does not replace the words.
- `load()` reads at most 297 bytes through [`read_asset_into`](packages.md#assets). A missing, shorter or longer file, a wrong header, a folder in its place, a read error, lack of memory and a volume that is not mounted all give `None`. Interrupts propagate. Nothing imports or runs package code.

The module imports nothing until `load()` is called. It decodes the frozen art on first use and keeps it.

## Image

The module is frozen into the U01 image, so every image built on it carries it. The exception is the [CTF image](ctf-flash.md), which leaves out modules that nothing imports; the change that makes the shell import the icons has to put it back.

| Image | Free in the firmware partition before GH01 | With GH01 |
| --- | --- | --- |
| V1 candidate | 415,776 B | 410,620 B |
| CTF badge | 409,004 B | 403,848 B |
| Netnative candidate | 336,932 B | 331,768 B, 4,088 B above its 320 KiB reserve |

Static SRAM is unchanged. Drawing time and the heap an open page needs have not been measured. On the host a decoded icon is a `bytes` of 4 bytes per run.

## Tests

`nix build .#checks.x86_64-linux.launcher-icon-tests` runs:

- [`test_icon.py`](../tools/launcher_icons/test_icon.py): the converter over every PNG filter and type it takes and its refusals, the palette against the module, the eleven entries, the generated files against the drawings, and the row numbers against the modules that register them;
- [`icons.py`](../experiment/launcher/test/icons.py) on the unix port with a real FAT volume: the four app folders installed whole, every pixel as drawn, fallbacks for each package kind, bad and oversized files, injected and real read errors, removal after a scan and drawing without a volume. [`icons_mutants.py`](../experiment/launcher/test/icons_mutants.py) removes one safeguard at a time, and each mutant must fail.

Still open on a badge: how the icons read at arm's length and at low backlight, whether the two greens stay apart, and the time a page of six takes to load and draw.
