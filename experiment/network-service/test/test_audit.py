# SPDX-License-Identifier: Apache-2.0
"""The adapter comparison in audit.py on synthetic disassembly: only the
verified __path__ qstr load in zeniba_import may change its immediate."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import audit  # noqa: E402

# zeniba_import as objdump prints it: the __path__ load as movw (P04, qstr
# 879) or mov.w (P07, qstr 880), then an unrelated mov.w immediate.
TEMPLATE = """
100c08dc <zeniba_import>:
100c08dc:\te92d 4ff0 \tstmdb\tsp!, {{r4, r5, lr}}
100c0976:\tf44f 71bb \tmov.w\tr1, #{other}\t@ 0x176
100c0bf0:\t4620      \tmov\tr0, r4
100c0bf2:\tf44f 715c \t{op}\tr1, #{path}\t@ 0x370
100c0bf6:\taa0c      \tadd\tr2, sp, #48\t@ 0x30
100c0bf8:\tf757 ff4e \tbl\t{call:08x} <{callee}>
100c0bfc:\t980c      \tldr\tr0, [sp, #48]\t@ 0x30

100c0c00 <zeniba_other>:
100c0c00:\tf44f 715c \tmov.w\tr2, #{other}\t@ 0x370
"""


SCRATCH = tempfile.TemporaryDirectory()


def dis(op="movw", path=879, other=374, callee="mp_load_method_maybe", call=0x10018A9C):
    with tempfile.NamedTemporaryFile("w", suffix=".dis", dir=SCRATCH.name, delete=False) as f:
        f.write(TEMPLATE.format(op=op, path=path, other=other, callee=callee, call=call))
    return f.name


def compare(p04, p07, q04=879, q07=880):
    want = audit.P04_FUNCTION
    l04, l07 = {}, {}
    a = audit.functions(p04, want, {"__path__": q04}, l04)
    b = audit.functions(p07, want, {"__path__": q07}, l07)
    return a, b, l04, l07


class AdapterComparison(unittest.TestCase):
    def test_path_qstr_number_and_encoding_ignored(self):
        a, b, l04, l07 = compare(dis(), dis(op="mov.w", path=880, call=0x10018A98))
        self.assertEqual(a, b)
        self.assertEqual(l04, {"zeniba_import": 1})
        self.assertEqual(l07, {"zeniba_import": 1})

    def test_unrelated_mov_w_immediate_differs(self):
        a, b, _, _ = compare(dis(), dis(op="mov.w", path=880, other=375))
        self.assertNotEqual(a["zeniba_import"], b["zeniba_import"])
        self.assertNotEqual(a["zeniba_other"], b["zeniba_other"])

    def test_other_value_is_not_the_path_qstr(self):
        # The same instruction with a number that is not the image's
        # __path__ qstr stays as it is and differs.
        a, b, _, l07 = compare(dis(), dis(op="mov.w", path=880), q07=881)
        self.assertNotEqual(a["zeniba_import"], b["zeniba_import"])
        self.assertEqual(l07, {"zeniba_import": 0})

    def test_load_for_another_callee_is_not_rewritten(self):
        a, b, _, l07 = compare(dis(), dis(op="mov.w", path=880, callee="mp_load_attr"))
        self.assertNotEqual(a["zeniba_import"], b["zeniba_import"])
        self.assertEqual(l07, {"zeniba_import": 0})

    def test_only_zeniba_import(self):
        # mov.w of the __path__ number elsewhere is compared as is.
        a, b, _, _ = compare(dis(other=879), dis(op="mov.w", path=880, other=880))
        self.assertNotEqual(a["zeniba_other"], b["zeniba_other"])


if __name__ == "__main__":
    unittest.main()
