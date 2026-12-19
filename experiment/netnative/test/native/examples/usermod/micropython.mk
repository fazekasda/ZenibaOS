# SPDX-License-Identifier: Apache-2.0
#
# N61: the staged loader with the N60 guest resolver seam, the real modznet
# (N14) and znet_socket/znet_poll (N57/N58), over the socket service model of
# the N57 fixture (zstest.c), the resolver/DNS fixture of N60 (zngtest.c) and
# the modznet runtime fixture (zntest.c). The two fixture runtimes take their
# binding from zntest.c: zstest.c and zngtest.c skip their own zi_port_bound and
# lock stubs under the EXTERNAL_RUNTIME defines.
ZENIBA_RUNTIME_DIR ?= $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR ?= $(USERMOD_DIR)/../../../../../../firmware/net
FIXTURES := $(USERMOD_DIR)/../..

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_loader.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_guest.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/resolver.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_socket.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_poll.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_wlan.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_net_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/modznet.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zltest.c
SRC_USERMOD += $(FIXTURES)/guest_resolver/usermod/zngtest.c
SRC_USERMOD += $(FIXTURES)/socket/usermod/zstest.c
SRC_USERMOD += $(FIXTURES)/modznet/usermod/zntest.c

CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) \
	-I$(FIXTURES)/guest_resolver/include -I$(FIXTURES)/guest_resolver/usermod \
	-I$(FIXTURES)/socket/usermod -I$(FIXTURES)/modznet/usermod \
	-DZNET_WITH_GUEST_RESOLVER -DZNGTEST_EXTERNAL_RUNTIME -DZSTEST_EXTERNAL_RUNTIME \
	-DZNB_TEST_HEADER='"zntest.h"'
