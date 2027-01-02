# Writing an app for the Rust experiment

This is the first page. The experiment's apps are written for it alone: V1 apps do not run. No badge has run any of this. `rust/suite` and `zeniba-host` run MicroPython's tests on a computer, but `zeniba-host` has no screen yet, so `draw` has been tried only in the emulator.

## An app

An app is a folder under `rust-apps/` on the drive with a `main.py` in it. It runs in the foreground until HOME ends it. There is one loop for everything:

```python
import zeniba

for kind, what in zeniba.events(every=1000):
    if kind == zeniba.PRESS and what == zeniba.A:
        print("A")
    elif kind == zeniba.TICK:
        print("a second")
```

`zeniba.on_exit(function)` runs `function` when the app is stopped or ends. It has half a second.

## The screen

```python
import zeniba, draw

frame = draw.frame()
for event in zeniba.events(every=100):
    frame.clear(draw.BLACK)
    frame.text("Hello", 10, 10)
    frame.present()
```

`draw.frame()` is the screen, 320 by 240 pixels. `draw.frame(low=True)` is 160 by 120, shown doubled, which is a quarter of the work. There is one screen: a second call gives the same one, and one with another `low` clears it to black. Only the app in front has it: in the background `draw.frame` raises `OSError`.

| Method | Does |
| --- | --- |
| `frame.clear(colour=draw.BLACK)` | Fills the screen |
| `frame.fill_rect(x, y, w, h, colour)` | Fills a rectangle. What lies outside is left out |
| `frame.text(text, x, y, colour=draw.WHITE, scale=1)` | Writes one line, `x`, `y` at its top left, 5 by 7 pixels a character times `scale`. At most 256 bytes |
| `frame.present()` | Shows the picture, and waits until the screen is the app's again |
| `frame.width`, `frame.height` | The size |

Colours are `draw.BLACK`, `WHITE`, `RED`, `GREEN`, `BLUE`, `YELLOW`, or `draw.rgb(red, green, blue)` with each from 0 to 255.

Nothing is seen before `present`. While the system shows a page over the app, `present` waits until the page is gone, and the app does not run. In `on_exit` there may be no screen: drawing then raises `OSError`.
