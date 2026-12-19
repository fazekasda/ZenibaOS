# SPDX-License-Identifier: Apache-2.0
#
# N60: the staged zeniba_loader.c with the guest resolver patch, its
# znet_guest.c seam, the real N23 resolver over the scripted DNS client and
# the native module definitions whose globals the managed modules copy
# (znet_wlan.c N59, znet_socket.c N57, znet_poll.c N58). The `_zltest`
# binding drives the loader and `_zngtest` binds the resolver and supplies
# the stock modules for unbound imports.
ZENIBA_RUNTIME_DIR ?= $(USERMOD_DIR)/../../../../../../firmware/runtime

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_loader.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_guest.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/resolver.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_socket.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_poll.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_wlan.c
SRC_USERMOD += $(USERMOD_DIR)/../../../../../../firmware/runtime/tests/unix/zeniba/zltest.c
SRC_USERMOD += $(USERMOD_DIR)/zngtest.c

CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(USERMOD_DIR)/../include -I$(USERMOD_DIR) \
	-DZNET_WITH_GUEST_RESOLVER
