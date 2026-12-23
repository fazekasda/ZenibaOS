# SPDX-License-Identifier: Apache-2.0
#
# GH01 mutants of zeniba_icons.py for icons.py, run by run.py.
M = "zeniba_icons.py"
MUTANTS = (
    ("no header check", [(" or bytes(data[:len(HEADER)]) != HEADER", "")], "bad file: magic", M),
    ("no length check", [("len(data) != FILE_BYTES or ", "len(data) < 0 or ")], "decode: only the exact length", M),
    ("longer files truncated", [("        n = zeniba_packages.read_asset_into(pkg, FILE, buf)\n",
                                 "        d = open(zeniba_packages.asset_path(pkg, FILE), 'rb').read(FILE_BYTES)\n"
                                 "        n = len(d)\n        buf[:n] = d\n")], "bad file: long", M),
    ("errors escape", [("    except Exception:  # noqa: BLE001 - a broken picture must not break Home\n",
                        "    except ValueError:\n")], "bad file", M),
    ("interrupts swallowed", [("    except Exception:  # noqa: BLE001 - a broken picture must not break Home\n",
                               "    except BaseException:\n")], "an interrupt propagates", M),
    ("package art ignored", [("    icon = load(pkg)\n    if icon is not None:", "    icon = None\n    if icon:")],
     "uses its own icon", M),
    ("kind ignored", [("kind = pkg.kind()", "kind = None")], "generic worker", M),
    ("left pixel swapped", [("c = b & 15 if x & 1 else b >> 4", "c = b >> 4 if x & 1 else b & 15")],
     "pixel for pixel", M),
    ("transparent drawn", [("            if c:\n", "            if True:\n")], "pixel for pixel", M),
    ("unknown row has no icon", [("return generic(None) if name is None", "return None if name is None")],
     "an unknown row", M),
)
