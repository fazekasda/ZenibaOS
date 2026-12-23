# SPDX-License-Identifier: Apache-2.0
import _zeniba as z
import _zeniba_board as b
import zeniba_ipc as ipc

gen = rid = 0
state = "Ready"
key = ""
count = 0
dirty = True


def draw():
    global dirty
    if not b.ready():
        return
    b.fill(0, 0, 160, 120, 0x0064)
    b.text(5, 5, "CTF MINI", 2, 0x47BD)
    b.text(5, 27, state, 1, 0xFE8B)
    if key:
        lines = ("Wi-Fi: ParcelDesk-7", "Key: " + key, "http://192.168.4.1/", "Received: %d" % count)
    else:
        lines = ("Phone to badge messages", "Read in Citizen Inbox", "Set an inbox PIN first")
    for i in range(len(lines)):
        b.text(5, 42 + i * 14, lines[i], 1, 0xF7BF)
    b.text(5, 106, "A Stop hotspot" if gen else "B Start hotspot", 1, 0x47BD)
    dirty = b.present() != 0


def reply(ctx, n, status, value):
    global rid, state, key, count, dirty
    if n != rid:
        return
    rid = 0
    if status == ipc.OK and value:
        state, key, count = value
        dirty = True


def tick(ctx, handle):
    global rid, gen, state, key, dirty
    if gen and z.occupant(1) != gen:
        gen = rid = 0
        state, key, dirty = "Worker stopped", "", True
    if gen and not rid:
        try:
            import zeniba_ctfcontrols
            token = ipc.lookup("minimail")
            if token is not None:
                rid = max(0, ipc.request(token, [zeniba_ctfcontrols.ticket()], reply, 2000))
        except ImportError:
            pass
    if dirty:
        draw()


def start(ctx):
    draw()
    z.after(500, tick, 500)


def on_event(ctx, kind, arg):
    global gen, state, key, dirty, rid, count
    if kind == 0x4201:
        if arg == 8 and not gen:
            gen = max(0, z.spawn_worker(3))
            state = "Starting..." if gen else "Worker slot busy"
            count = 0
        elif arg == 16 and gen:
            z.stop(1, gen)
            gen = rid = 0
            key, state = "", "Stopped"
    elif kind != 0x4202:
        return
    dirty = True
    draw()
