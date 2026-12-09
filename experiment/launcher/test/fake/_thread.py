# SPDX-License-Identifier: Apache-2.0
#
# Host stand-in for _thread in the U01 shell fixtures, whose port has no
# threads. The _zeniba stand-in dispatches both slots on one thread, so the
# shell's start of the core 1 loop only marks it ready. Locks are no-ops.
started = []


class _Lock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def acquire(self, *a):
        return True

    def release(self):
        pass


def allocate_lock():
    return _Lock()


def stack_size(n=0):
    return 0


def start_new_thread(fn, args):
    started.append(fn)
    fn(*args)
