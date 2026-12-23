
# K16: the runtime's two questions, appended to a copy of the _zeniba fake by
# the checks that run the shell with patches/k16-shell-stuck.patch.

stuck = stuck_gen = 0


def _board():
    return _sys.modules["_zeniba_board"]


def take_stuck():
    global stuck
    gen, stuck = stuck, 0
    return gen


def stuck_worker():
    return stuck_gen
