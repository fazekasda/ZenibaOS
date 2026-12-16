# SPDX-License-Identifier: Apache-2.0
#
# N05b: the deterministic fake clock and port, with its `_netfake` binding,
# for the netnative host tests only. netfake.c has no MicroPython
# dependency, so later rows can link it under their own C bindings.
SRC_USERMOD += $(USERMOD_DIR)/netfake.c
SRC_USERMOD += $(USERMOD_DIR)/modnetfake.c
CFLAGS_USERMOD += -I$(USERMOD_DIR)
