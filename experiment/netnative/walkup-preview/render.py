# SPDX-License-Identifier: Apache-2.0
#
# N79 walk-up UI previews. Loads the walk-up app's render(sh) from
# experiment/netnative/examples/walkup/main.py with a recording sh and writes
# one SVG per affected screen state. The screen is the 160 by 120 RGB565
# layout of zeniba_ui.py, drawn at four times its size. Text is set in a
# monospace face on the same six-pixel cell grid, so the preview shows layout,
# colour and fit; it does not reproduce the 5 by 7 panel glyphs.
#
# Before writing, every state is checked: each text run must end inside the
# panel and each fill must stay inside it. A failure names the state and the
# run. The committed previews under ./previews must match the output byte for
# byte; the nix check compares them.
#
# usage: render.py <repository root> <output directory>
import importlib.util
import os
import sys
import types

W = 160
H = 120
X = 2
GLYPH_PX = 6  # one cell at scale 1, zeniba_ui.CELL
SCALE = 4
APP = "experiment/netnative/examples/walkup/main.py"

# Defaults of the app's S dict; each state overrides the fields it shows.
BASE = {
    "radio": None,
    "server": None,
    "timer": None,
    "op": None,
    "sh": None,
    "want": True,
    "keymode": "open",
    "portal": "off",
    "phase": "up",
    "owner": "walk-up app",
    "note": "",
    "ticks": 0,
}

STATES = [
    ("open-portal-on", {"portal": "on"}),
    ("open-portal-off", {"portal": "off", "want": False}),
    ("protected-portal-on", {"keymode": "protected", "portal": "on"}),
    ("portal-pending", {"portal": "pending"}),
    ("portal-failed", {"portal": "failed", "note": "Portal failed"}),
    ("port-busy", {"phase": "failed", "portal": "off", "note": "Port 80 is busy"}),
    ("link-lost", {"phase": "down", "portal": "off", "note": "Link lost"}),
    ("radio-busy", {"phase": "busy", "owner": "", "portal": "off",
                    "note": "Radio claim refused"}),
    ("released", {"phase": "released", "owner": "saved network", "portal": "off"}),
    ("reboot-needed", {"phase": "reboot", "owner": "walk-up app", "portal": "off",
                       "note": "Reboot needed: release failed"}),
]


class Canvas:
    # The sh contract of zeniba_shell.py: fill(x, y, w, h, color) and
    # text(x, y, s, color, scale). Records the calls in order.
    def __init__(self):
        self.ops = []

    def fill(self, x, y, w, h, color):
        self.ops.append(("fill", x, y, w, h, color))

    def text(self, x, y, s, color=0, scale=1):
        self.ops.append(("text", x, y, s, color, scale))

    def present(self):
        pass


def install_stubs():
    # The app imports znet and _zeniba at load time. Previews never run the
    # radio, so every call that would reach it fails loudly.
    def refused(*args, **kwargs):
        raise RuntimeError("preview: radio call from a render")

    znet = types.ModuleType("znet")
    znet.SOURCE_LINK = "link"
    znet.PHASE_UP = 1
    znet.REQUEST = 2
    znet.CLOSED = 3
    znet.claim_radio = refused
    znet.watch = refused
    znet.unwatch = refused
    znet.events = refused
    znet.http_listen = refused
    sys.modules["znet"] = znet
    zeniba = types.ModuleType("_zeniba")
    zeniba.after = refused
    zeniba.cancel = refused
    sys.modules["_zeniba"] = zeniba


def load_app(root):
    install_stubs()
    path = os.path.join(root, APP)
    spec = importlib.util.spec_from_file_location("walkup_main", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_fit(name, ops):
    for op in ops:
        if op[0] == "fill":
            _, x, y, w, h, _ = op
            if x < 0 or y < 0 or x + w > W or y + h > H:
                raise SystemExit("%s: fill leaves the panel: %r" % (name, op))
        else:
            _, x, y, s, _, scale = op
            right = x + len(s) * GLYPH_PX * scale - scale
            if x < 0 or y < 0 or right > W or y + 7 * scale > H:
                raise SystemExit("%s: text does not fit: %r" % (name, op))


def rgb(c):
    r = ((c >> 11) & 31) * 255 // 31
    g = ((c >> 5) & 63) * 255 // 63
    b = (c & 31) * 255 // 31
    return "#%02x%02x%02x" % (r, g, b)


def escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def to_svg(title, ops):
    out = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">'
        % (W * SCALE, H * SCALE, W, H),
        "  <title>%s</title>" % escape(title),
    ]
    for op in ops:
        if op[0] == "fill":
            _, x, y, w, h, color = op
            out.append('  <rect x="%d" y="%d" width="%d" height="%d" fill="%s"/>'
                       % (x, y, w, h, rgb(color)))
        else:
            _, x, y, s, color, scale = op
            out.append(
                '  <text x="%d" y="%d" font-family="monospace" font-size="%d" '
                'textLength="%d" lengthAdjust="spacingAndGlyphs" fill="%s" '
                'xml:space="preserve">%s</text>'
                % (x, y + 7 * scale, 9 * scale, len(s) * GLYPH_PX * scale - scale,
                   rgb(color), escape(s)))
    out.append("</svg>")
    return "\n".join(out) + "\n"


def main(argv):
    if len(argv) != 3:
        raise SystemExit("usage: render.py <repository root> <output directory>")
    root, outdir = argv[1], argv[2]
    app = load_app(root)
    os.makedirs(outdir, exist_ok=True)
    for name, fields in STATES:
        app.S.clear()
        app.S.update(BASE)
        app.S.update(fields)
        canvas = Canvas()
        app.render(canvas)
        check_fit(name, canvas.ops)
        with open(os.path.join(outdir, name + ".svg"), "w") as f:
            f.write(to_svg(name, canvas.ops))
    print("walkup previews: %d states" % len(STATES))


if __name__ == "__main__":
    main(sys.argv)
