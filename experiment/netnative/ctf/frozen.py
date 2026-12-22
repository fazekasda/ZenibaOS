#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The frozen Python of the CTF image: what is in it and why (CTF20).

An app never sees a frozen module (docs/author-guide.md, "Imports and files"),
so one is of use only to the firmware's own Python or at the console. This
script reads the sources that the image froze and follows the imports from the
files the port runs by name. It fails when

  * a frozen module is reached from none of them. That is how a removed module
    that comes back is found, and a new one that nothing uses;
  * a frozen module imports a name that is neither frozen nor built in, so
    something that was left out is needed;
  * a module imports by a computed name, or runs source text, in a place that
    this script does not know.

usage: frozen.py --sources DIR --builtins FILE [--mpy DIR]

DIR holds the sources under their module paths. FILE has one built-in module
name a line, as MicroPython registered them. The second DIR is the build's
frozen_mpy, whose files must be the same modules. Prints a report and exits
with status 1 after a failure.
"""
import argparse
import ast
import pathlib
import sys

# What the port or a person at the console runs by name.
ROOTS = {
    "_boot_fat": "the port runs it first (ports/rp2/main.c)",
    "boot": "the port runs it (ports/rp2/main.c)",
    "main": "the port runs it (ports/rp2/main.c)",
    "_msc": "typed at the console for USB disk mode (docs/usb-disk.md)",
}
# Imports by a computed name: the module, and the tuple that has the names.
# None is the built-in loop in _boot_fat, whose names need not exist.
COMPUTED = {
    "_boot_fat": None,
    "zeniba_shell": "EXTENSIONS",
    "zeniba_prefs": "PAGES",
}
# What may run source text. Neither text imports anything.
RUNS_TEXT = {
    "rp2": "one PIO instruction that the caller wrote",
    "zeniba_profile": "the class behind zeniba_wearer",
}


def module_name(path):
    parts = list(path.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def read_modules(root):
    """{module name: syntax tree} of the .py files below root."""
    return {module_name(p.relative_to(root)): ast.parse(p.read_text(), str(p))
            for p in sorted(root.rglob("*.py"))}


def imports(name, tree):
    """(names, problems): what the module imports, wherever in it."""
    names, problems = set(), []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                problems.append("%s: a relative import in line %d" % (name, node.lineno))
            else:
                names.add(node.module)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ("exec", "eval", "compile") and name not in RUNS_TEXT:
                problems.append("%s: %s() in line %d may hide imports" % (name, node.func.id, node.lineno))
            if node.func.id != "__import__":
                continue
            arg = node.args[0] if node.args else None
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                names.add(arg.value)
            elif name not in COMPUTED:
                problems.append("%s: an import by a computed name in line %d" % (name, node.lineno))
    return names, problems


def listed(name, tree):
    """The strings of the tuple that COMPUTED names for this module."""
    wanted = COMPUTED.get(name)
    if wanted is None:
        return set()
    for node in tree.body:
        if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple)
                and any(isinstance(t, ast.Name) and t.id == wanted for t in node.targets)):
            return {e.value for e in node.value.elts if isinstance(e, ast.Constant)}
    raise SystemExit("frozen.py: %s has no tuple %s" % (name, wanted))


def check(modules, builtins):
    """(report lines, problems)."""
    users, problems = {name: [] for name in modules}, []
    edges = {}
    for name, tree in modules.items():
        found, bad = imports(name, tree)
        problems += bad
        for wanted in sorted(found):
            if wanted not in modules and wanted not in builtins:
                problems.append("%s imports %s, which is neither frozen nor built in" % (name, wanted))
        # An extension that is not frozen is skipped by the shell.
        edges[name] = {n for n in found | listed(name, tree) if n in modules}
        for wanted in edges[name]:
            users[wanted].append(name)
    problems += ["%s is not frozen" % name for name in ROOTS if name not in modules]
    reached, todo = set(), [name for name in ROOTS if name in modules]
    while todo:
        name = todo.pop()
        if name not in reached:
            reached.add(name)
            todo += edges[name]
    lines = []
    for name in sorted(modules):
        why = [ROOTS[name]] if name in ROOTS else []
        why += ["imported by " + ", ".join(sorted(users[name]))] if users[name] else []
        lines.append("frozen %s: %s" % (name, "; ".join(why) or "nothing"))
        if name not in reached:
            problems.append("%s is frozen and nothing reaches it" % name)
    return lines, problems


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sources", type=pathlib.Path, required=True)
    p.add_argument("--builtins", type=pathlib.Path, required=True)
    p.add_argument("--mpy", type=pathlib.Path)
    args = p.parse_args()
    modules = read_modules(args.sources)
    builtins = set(args.builtins.read_text().split())
    lines, problems = check(modules, builtins)
    if not modules or not {"sys", "_zeniba"} <= builtins:
        problems.append("the sources or the built-in names were not read")
    if args.mpy:
        built = {module_name(f.relative_to(args.mpy)) for f in args.mpy.rglob("*.mpy")}
        if built != set(modules):
            problems.append("the build froze other modules: %s" % sorted(built ^ set(modules)))
    print("\n".join(lines))
    for problem in problems:
        print("FAIL  " + problem)
    print("%d frozen modules, %d problems" % (len(modules), len(problems)))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
