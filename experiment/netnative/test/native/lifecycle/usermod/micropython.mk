# SPDX-License-Identifier: Apache-2.0
#
# N80: a copy of the N52 radio usermod (test/native/radio/usermod) with the
# same zeniba-netlifecycle sources; the bridge comes from run.sh. N52: the badge's znet_radio.c and modznet.c (built with ZNET_WITH_RADIO),
# zeniba_net_ops.c and zeniba_ops.c unchanged, with the `_znrtest` binding
# that plays the runtime and core 0, and the Rust bridge (ZENIBA_RADIO_LIB)
# that runs the real claim.rs, mode.rs and scan.rs behind the service table.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR := $(USERMOD_DIR)/../../../../../../firmware/net

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_net_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/modznet.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_radio.c
SRC_USERMOD += $(USERMOD_DIR)/znrtest.c
# znrtest.h makes the allocation of the Radio object fail on request.
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) -I$(USERMOD_DIR) \
	-DZNET_WITH_RADIO -DZNR_TEST_HEADER='"znrtest.h"'
LDFLAGS_USERMOD += $(ZENIBA_RADIO_LIB) -lpthread -ldl
