# SPDX-License-Identifier: Apache-2.0
#
# N78: the badge's znet_http_server.c and znet_portal.c with modznet.c
# (ZNET_WITH_HTTP_SERVER and ZNET_WITH_PORTAL), zeniba_ops.c and
# zeniba_net_ops.c unchanged, the `_zptest` runtime/transport/service model,
# and the Rust library (ZENIBA_PORTAL_LIB) of the real N65 to N67 HTTP server
# rules, ffi/http_server.rs, portal.rs and ffi/portal.rs.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR := $(USERMOD_DIR)/../../../../../../firmware/net

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_net_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/modznet.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_http_server.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_portal.c
SRC_USERMOD += $(USERMOD_DIR)/zptest.c
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) -I$(USERMOD_DIR) \
	-DZNET_WITH_HTTP_SERVER -DZNET_WITH_PORTAL -DZNHT_TEST
LDFLAGS_USERMOD += $(ZENIBA_PORTAL_LIB) -lpthread -ldl
