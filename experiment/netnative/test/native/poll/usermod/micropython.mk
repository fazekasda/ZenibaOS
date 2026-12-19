# SPDX-License-Identifier: Apache-2.0
#
# N58: the badge's znet_poll.c and znet_socket.c unchanged, with the `_zstest`
# binding of the N57 fixture (one model of the service, shared). The model
# answers poll() from the readiness contract in znet_socket.h.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR := $(USERMOD_DIR)/../../../../../../firmware/net
ZENIBA_MODEL_DIR := $(USERMOD_DIR)/../../socket/usermod

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_socket.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_poll.c
SRC_USERMOD += $(ZENIBA_MODEL_DIR)/zstest.c
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) -I$(ZENIBA_MODEL_DIR) '-DZNSK_ALLOC_HOOK()=({ extern void zstest_alloc_hook(void); zstest_alloc_hook(); })'
