# SPDX-License-Identifier: Apache-2.0
#
# N57: the badge's znet_socket.c unchanged, with the `_zstest` binding that
# plays the runtime (the bound instance) and the service behind the sockets.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR := $(USERMOD_DIR)/../../../../../../firmware/net

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_socket.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_poll.c
SRC_USERMOD += $(USERMOD_DIR)/zstest.c
# ZNSK_ALLOC_HOOK runs where accept() builds its result, to inject a failed
# allocation after the service created the child.
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) -I$(USERMOD_DIR) '-DZNSK_ALLOC_HOOK()=({ extern void zstest_alloc_hook(void); zstest_alloc_hook(); })'
