#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Tests of ctf/ap.py and ctf/stack.py on small disassemblies. The real images are
checked by tufty2350-ctf.

  python3 -I test_ap.py --ctf <directory of ap.py and stack.py>
"""
import argparse
import importlib.util
import pathlib
import struct
import sys

failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Code:
    """Functions one after the other, as objdump prints them. A line is "op operands",
    with <name> or <name+0x10> for a place, or ".word 0x..." and the like."""

    def __init__(self, base=0x10001000):
        self.at, self.functions = base, []

    def add(self, name, *lines):
        body, at = [], self.at
        for line in lines:
            op, _, ops = line.partition(" ")
            wide = ".w" in op or op in ("bl", "tbb", "tbh", "stmdb", "ldmia")
            size = {".word": 4, ".short": 2, ".byte": 1}.get(op, 4 if wide else 2)
            body.append((at, size, op, ops))
            at += size
        self.functions.append((name, self.at, body))
        self.at = (at + 15) & ~15
        return self

    def lines(self):
        places = {n: a for n, a, _ in self.functions}
        out = []
        for name, start, body in self.functions:
            out.append("%08x <%s>:" % (start, name))
            for at, size, op, ops in body:
                if op in (".word", ".short", ".byte"):
                    v = ops
                    if v.startswith("&"):
                        v = "0x%x" % (places[v[1:]] | 1)
                    out.append("%08x:\t%0*x \t%s\t%s" % (at, 2 * size, int(v, 16), op, v))
                    continue
                if "<" in ops:
                    before, place = ops.split("<")
                    n, _, off = place.rstrip(">").partition("+")
                    ops = "%s%08x <%s>" % (before, places[n] + int(off or "0", 16), place.rstrip(">"))
                hw = " ".join(["bf00"] * (size // 2))
                out.append("%08x:\t%s \t%s\t%s" % (at, hw, op, ops))
            out.append("")
        return out


def stack_tests(s):
    leaf = ("leaf", "push {r4, lr}", "sub sp, #56", "add sp, #56", "pop {r4, pc}")

    def image(code, **kw):
        return s.Image(code.lines(), b"", kw.pop("calls", {}), **kw)

    img = image(Code().add(*leaf).add("a", "push {r4, r5, r6, lr}", "bl <leaf>", "pop {r4, r5, r6, pc}"))
    check(img.deepest("leaf")[0] == 64 and img.deepest("a")[0] == 80, "pushes, frames and calls add up")
    img = image(Code().add(*leaf).add("a", "stmdb sp!, {r4, r5, r6, r7, r8, lr}", "vpush {d8-d9}", "bl <leaf>",
                                      "vpop {d8-d9}", "ldmia sp!, {r4, r5, r6, r7, r8, pc}"))
    check(img.deepest("a")[0] == 24 + 16 + 64, "wide pushes and floating point registers count")
    img = image(Code().add(*leaf).add("a", "push {r4, lr}", "pop {r4, lr}", "b.w <leaf>"))
    check(img.deepest("a")[0] == 64, "a tail call stands on the caller's place")
    for branch in ("beq.n", "bls.n", "bhi.n", "blt.n", "ble.n", "blo.n", "bmi.n"):
        code = Code().add(*leaf).add("a", "push {r4, lr}", branch + " <a+0x6>", "pop {r4, pc}", "bl <leaf>", "pop {r4, pc}")
        check(image(code).deepest("a")[0] == 72, "%s is followed" % branch)
    img = image(Code().add(*leaf).add("a", "push {r4, lr}", "cbz r0, <a+0x6>", "pop {r4, pc}", "bl <leaf>", "pop {r4, pc}"))
    check(img.deepest("a")[0] == 72, "cbz is followed")

    # Two cases: the first returns, the second calls. Halfwords and bytes as data.
    table = Code().add(*leaf).add("a", "push {r4, lr}", "tbb [pc, r0]", ".short 0x0201", "pop {r4, pc}", "bl <leaf>", "pop {r4, pc}")
    check(image(table).deepest("a")[0] == 72, "a switch by bytes is followed")
    table = Code().add(*leaf).add("a", "push {r4, lr}", "tbh [pc, r0, lsl #1]", ".word 0x00030002", "pop {r4, pc}", "bl <leaf>", "pop {r4, pc}")
    check(image(table).deepest("a")[0] == 72, "a switch by halfwords is followed")
    # a starts at 0x10001010.
    table = Code().add(*leaf).add("a", "push {r4, lr}", "ldr.w pc, [r3, r0, lsl #2]", ".word 0x1000101f", ".word 0x10001021",
                                  "pop {r4, pc}", "bl <leaf>", "pop {r4, pc}")
    check(image(table).deepest("a")[0] == 72, "a switch by addresses is followed")

    def unknown(code, what, **kw):
        try:
            image(code, **kw).deepest("a")
        except s.Unknown as e:
            check(what in str(e), "%s is an error (%s)" % (what, e))
        else:
            check(False, "%s is an error" % what)

    unknown(Code().add(*leaf).add("a", "push {r4, lr}", "pop {r4, pc}", "bl <leaf>", "pop {r4, pc}"), "no branch leads to the call")
    unknown(Code().add("a", "sub.w sp, sp, #%d" % (s.STACK + 8), "bx lr"), "more than all of core 0's stack")
    unknown(Code().add("a", "sub.w sp, sp, #64", "b.n <a>"), "more than all of core 0's stack")
    unknown(Code().add("a", "push {r4, lr}", "blx r3", "pop {r4, pc}"), "no function gone", calls={"a": ["gone"]})

    pointer = Code().add(*leaf).add("a", "push {r4, lr}", "blx r3", "pop {r4, pc}")
    img = image(pointer)
    img.deepest("a")
    check(list(img.undeclared) == ["a"], "a pointer call that is not declared is reported")
    img = image(pointer, calls={"a": ["leaf", 100]})
    check(img.deepest("a")[0] == 108 and not img.undeclared, "a declared one counts, as a name or a number")
    img = image(Code().add(*leaf).add("a", "push {r4, lr}", "bl <leaf>", "pop {r4, pc}"), ends={"leaf"})
    check(img.deepest("a")[0] == 8, "an end counts as nothing")
    img = image(Code().add(*leaf).add("a", "push {r4, lr}", "bl <leaf>", "pop {r4, pc}"), edges={("a", "leaf"): None})
    check(img.deepest("a")[0] == 8, "a call that is not made counts as nothing")
    veneer = Code().add(*leaf).add("__leaf_veneer", "ldr.w pc, [pc]", ".word &leaf").add("a", "push {r4, lr}", "bl <__leaf_veneer>", "pop {r4, pc}")
    check(image(veneer).deepest("a")[0] == 72, "a veneer leads to its function")

    loop = Code().add("b", "push {r4, lr}", "bl <a>", "pop {r4, pc}")
    loop.add("a", "push {r4, r5, r6, lr}", "bl <b>", "pop {r4, r5, r6, pc}")
    img = image(loop)
    img.deepest("a")
    check(len(img.cycles) == 1, "a loop that is not declared is reported")
    img = image(loop, loops={"b": (2, "")})
    check(img.deepest("a")[0] == 24 * 3 and not img.cycles, "a declared one counts as often as it says")
    img = image(loop, hands_up={("b", "a"): 0}, budget=(2,))
    check(img.deepest("a")[0] == 24 * 3 and not img.cycles, "what is handed up counts as often as its budget")

    held = Code().add(*leaf).add("lwip_lock_acquire", "bx lr").add("lwip_lock_release", "bx lr").add(
        "a", "push {r4, lr}", "bl <lwip_lock_acquire>", "bl <leaf>", "bl <lwip_lock_release>", "pop {r4, pc}")
    img = image(held)
    check(img.deepest("a")[0] == 72 and img.before_pendsv("a") == 8, "PendSV does not come in under the lock")
    held = Code().add(*leaf).add("lwip_lock_acquire", "bx lr").add("lwip_lock_release", "bx lr").add(
        "a", "push {r4, lr}", "bl <lwip_lock_acquire>", "bl <lwip_lock_release>", "bl <leaf>", "pop {r4, pc}")
    check(image(held).before_pendsv("a") == 72, "but after it")

    img = image(Code().add(*leaf).add("a", "push {r4, lr}", "blx r3", "pop {r4, pc}"), calls={"a": ["gone", "leaf"]}, partial=True)
    check(img.deepest("a")[0] == 72, "a partial image leaves out the targets that it does not have")

    good = dict({r: 5000 for r in s.ROOTS}, **{r + ", then PendSV": 1000 for r in s.ROOTS})
    good.update({"PendSV, station": 4500, "PendSV, access point": 3000, "another interrupt": 300,
                 "native calls": 6000, "native calls, then PendSV": 4000,
                 "calls of the vendor": 5000, "calls of the vendor, then PendSV": 3000})
    check(not s.limits(good), "figures below the limits pass")
    check(s.total(good) == s.PYTHON_LIMIT + s.PYTHON + s.BUILTIN + 4000 + 2 * s.EXCEPTION + 4500 + 300,
          "the sum has PendSV on the point where it can come in")
    check(s.total(dict(good, **{"native calls": 9000})) == s.PYTHON_LIMIT + s.PYTHON + s.BUILTIN + 9000 + s.EXCEPTION + 300,
          "or takes the deepest native call, if that is more")
    for what in good:
        limit = s.LIMITS.get(what, s.LIMIT_BEFORE_PENDSV if what.endswith(", then PendSV") else s.LIMIT_ROOT)
        check(any(p.startswith(what + " takes") for p in s.limits(dict(good, **{what: limit + 8}))),
              "%s over its limit fails (mutant)" % what)
    free = s.STACK - s.MARGIN - s.total(good)
    over = dict(good, **{"another interrupt": 300 + free + 8})
    check(any("leaves less than" in p for p in s.limits(over)), "and the sum has a limit of its own (mutant)")
    check(s.MARGIN >= 3072, "which keeps 3,072 bytes free")

    def frames(*lines, ap=True, name="f"):
        return s.frames(image(Code().add(name, *lines)), ap)
    deep = ("sub.w sp, sp, #%d" % (s.FRAME + 8), "add.w sp, sp, #%d" % (s.FRAME + 8), "bx lr")
    check(not frames("sub sp, #64", "add sp, #64", "bx lr"), "a small frame passes")
    check(frames(*deep), "a frame over the limit fails (mutant)")
    excepted = "znx_wifi_forget_all"
    check(not frames(*deep, name=excepted), "unless FRAMES allows it")
    check(frames(*deep, name=excepted, ap=False), "in the image that it names (mutant)")
    check(frames("bx lr", name=excepted) == ["FRAMES names %s, which needs no exception" % excepted],
          "an exception that is not needed fails")

    def guard(stack=s.STACK, limit=s.PYTHON_LIMIT, msr="msr MSPLIM, r3", boot="zsg_boot_constructor", handler="zsg_fault"):
        bottom = 0x20080000 - 0x4000
        code = Code().add("main", "mov.w r1, #%d" % limit, "bx lr")
        code.add("zsg_boot", msr, "bx lr", ".word 0x%x" % bottom)
        code.add("zsg_boot_constructor", "b.w <zsg_boot>")
        code.add("zsg_fault", "bx lr").add("other", "bx lr")
        code.add("HardFault_Handler", "b.w <%s>" % handler)
        places = {n: a for n, a, _ in code.functions}
        vectors, inits = 0x10008000, 0x10009000
        elf = elf_file({"__StackBottom": bottom, "__StackTop": bottom + stack, "__GcHeapEnd": bottom,
                        "__vectors": vectors, "__init_array_start": inits, "__init_array_end": inits + 4},
                       {vectors + 12: places["HardFault_Handler"] | 1, inits: places[boot] | 1})
        return s.guard(s.Image(code.lines(), elf, {}), elf)
    check(not guard(), "an image with the stack and the guard passes")
    check(guard(stack=s.STACK - 0x1000), "a smaller stack fails (mutant)")
    check(guard(limit=s.STACK), "Python with another limit fails (mutant)")
    check(guard(msr="nop"), "a start that sets no stack limit fails (mutant)")
    check(guard(boot="other"), "a start that nothing calls fails (mutant)")
    check(guard(handler="other"), "a hard fault that does not go to the guard fails (mutant)")

    # K06: lwIP calls through these callbacks, and the walk has no targets for them.
    def callbacks(*extra):
        code = Code().add("PendSV_Handler", "bx lr")
        for name in s.IRQS + extra:
            code.add(name, "bx lr")
        symbols = dict.fromkeys(("__StackBottom", "__StackTop", "__GcHeapEnd", "__vectors",
                                 "__init_array_start", "__init_array_end"), 0)
        problems = s.measure(code.lines(), elf_file(symbols, {}), "", ap=False)[2]
        return "TCP extension callbacks are linked without stack call targets" in problems

    check(not callbacks(), "an image without TCP extension callbacks has no such problem")
    check(callbacks("tcp_ext_arg_set_callbacks"), "one with them does (mutant)")


def elf_file(symbols, words):
    """An ELF file with nothing but these symbols and words of the data, as far as
    ctf/stack.py reads one."""
    names, table = b"\0", bytes(16)
    for name, value in symbols.items():
        table += struct.pack("<IIIBBH", len(names), value, 0, 0x10, 0, 1)
        names += name.encode() + b"\0"
    symtab, strtab = 52, 52 + len(table)
    data = strtab + len(names)
    heads = [(0,) * 10, (0, 2, 0, 0, symtab, len(table), 2, 1, 4, 16), (0, 3, 0, 0, strtab, len(names), 0, 0, 1, 0)]
    heads += [(0, 1, 2, addr, data + 4 * i, 4, 0, 0, 4, 0) for i, addr in enumerate(words)]
    header = bytearray(52)
    struct.pack_into("<I", header, 32, data + 4 * len(words))
    struct.pack_into("<HH", header, 46, 40, len(heads))
    return (bytes(header) + table + names + struct.pack("<%dI" % len(words), *words.values())
            + b"".join(struct.pack("<10I", *h) for h in heads))


def ap_tests(a, s):
    def failing(checks):
        return [l for ok, l, _ in checks if not ok]
    every = a.SYMBOLS + a.DRIVER
    check(not failing(a.code_checks(every)), "an image with the access point passes")
    check(failing(a.code_checks(every[1:])), "one without the hook does not")
    check(not failing(a.without_checks("v1", a.DRIVER)), "another image may have the driver's part")
    check(failing(a.without_checks("v1", a.DRIVER + a.SYMBOLS[:1])), "and nothing of the game's")

    def guard(*lines, base=0x20001000):
        return failing(a.guard_checks(s, Code(base).add("other", "bx lr").add("guard_expired", *lines).lines()))
    check(not guard("movs r2, #67", "b.n <guard_expired+0x2>"), "a guard that writes and waits passes")
    check(guard("movs r2, #67", "b.n <guard_expired+0x2>", base=0x10001000), "one in flash does not")
    check(guard("push {r4, lr}", "bl <other>", "pop {r4, pc}"), "nor one that calls")

    class Elf:
        def __init__(self, vector, symbols):
            self.symbols, self.vector = symbols, vector

        def read(self, addr, size):
            return (self.vector | 1).to_bytes(size, "little")

    def fault(change=lambda lines: lines, vector=None, more=(), words=(0x20003000, 0x20004080),
              on="zsg_other_fault", end="bl <guard_expired>"):
        body = ["ldr r0, [pc, #20]", "ldrb r0, [r0, #0]", "cbnz r0, <zsg_other_fault+0x8>", "bkpt 0x0000",
                "movs r0, #0", "msr MSPLIM, r0", "ldr r0, [pc, #12]", "msr MSP, r0", "b.w <guard_expired>"]
        code = Code(0x20001000).add("guard_expired", "b.n <guard_expired>")
        code.add("zsg_before_reset", end, "bx lr")
        code.add("zsg_fault", "bx lr")
        code.add("zsg_other_fault", *(change(body) + [".word 0x%x" % w for w in words]))
        code.add("HardFault_Handler", "bpl.n <HardFault_Handler+0x6>", "b.w <zsg_fault>", "b.w <%s>" % on)
        symbols = {"__vectors": (0x10000000, 0), "znrc_guard_armed": (0x20003000, 1),
                   "znrc_fault_stack": (0x20004000, 128), "runtime_init_install_ram_vector_table": (0x10002000, 4)}
        symbols.update((m, (0x10002000, 4)) for m in more)
        entry = next(at for n, at, _ in code.functions if n == "HardFault_Handler")
        return failing(a.fault_checks(s, code.lines(), Elf(vector or entry, symbols)))
    check(not fault(), "vector 3 into the handler passes")
    check(fault(vector=0x10000000 + 0x11c), "one that leads elsewhere does not (mutant)")
    check(fault(lambda b: b[:-1] + ["b.n <zsg_other_fault>"]), "nor a handler that stays (mutant)")
    check(fault(on="zsg_fault"), "nor a guard that does not go on into it (mutant)")
    check(fault(end="bl <zsg_fault>"), "nor a stack overflow that leaves the access point up (mutant)")
    check(fault(lambda b: b[:5] + b[6:]), "nor one that leaves the stack limit (mutant)")
    check(fault(words=(0x20003000, 0x20082000)), "nor one with another stack (mutant)")
    check(fault(more=["exception_set_exclusive_handler"]), "nor an image that can set the vector again (mutant)")

    def ports(extra=(), init=("zrb_dhcp_start",), number=67):
        code = Code().add("udp_bind", "bx lr")
        for b in a.UDP_BIND:
            code.add(b, "push {r4, lr}", "movs r2, #%d" % (number if b == "dhcp_server_init" else 53), "bl <udp_bind>", "pop {r4, pc}")
        for i in init:
            code.add(i, "push {r4, lr}", "bl <dhcp_server_init>", "pop {r4, pc}")
        for e in extra:
            code.add(*e)
        return failing(a.port_checks(s, code.lines(), b""))
    check(not ports(), "the known callers pass")
    check(ports(init=("zrb_dhcp_start", "cyw43_cb_tcpip_init")) == ["only the radio runtime starts a DHCP server"],
          "a second start of the DHCP server fails (mutant)")
    check(ports(extra=[("other", ".word &dhcp_server_init")]) == ["only the radio runtime starts a DHCP server"],
          "and so does one through a pointer (mutant)")
    check(ports(extra=[("other", "movs r2, #67", "b.w <udp_bind>")]) == ["every function that binds a UDP port is known"],
          "a new caller of udp_bind() fails (mutant)")
    check(ports(number=68) == ["only the DHCP server binds port 67"], "a DHCP server on another port fails (mutant)")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ctf", type=pathlib.Path, required=True)
    args = p.parse_args()
    stack = load(args.ctf / "stack.py", "ctf_stack")
    stack_tests(stack)
    ap_tests(load(args.ctf / "ap.py", "ctf_ap"), stack)
    print("%d check(s) failed" % len(failures) if failures else "ctf access point audit tests: ok")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
