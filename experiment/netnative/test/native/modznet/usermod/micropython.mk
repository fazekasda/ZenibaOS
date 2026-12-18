# SPDX-License-Identifier: Apache-2.0
#
# N14: the badge's modznet.c, zeniba_net_ops.c and zeniba_ops.c unchanged,
# with the `_zntest` binding that plays the runtime: the bound instance, the
# operation callback roots, the dispatcher and core 0's publish and ready.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR := $(USERMOD_DIR)/../../../../../../firmware/net

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_net_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/modznet.c
SRC_USERMOD += $(USERMOD_DIR)/zntest.c
# zntest.h replaces the handle int conversion of modznet.c, to inject a
# failure after the reservation.
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) -I$(USERMOD_DIR) -DZNB_TEST_HEADER='"zntest.h"'
