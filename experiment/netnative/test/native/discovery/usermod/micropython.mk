# SPDX-License-Identifier: Apache-2.0
#
# N76: the badge's znet_discovery.c and znet_http_server.c with modznet.c
# (ZNET_WITH_HTTP_SERVER and ZNET_WITH_DISCOVERY), the real N74
# mdns_publish.c and N75 mdns_browse.c, zeniba_ops.c and zeniba_net_ops.c
# unchanged, the `_zdtest` runtime/transport/lwIP harness, the Rust library
# (ZENIBA_HTTP_LIB) of the N65 to N68 HTTP server rules and the pinned lwIP
# library (ZD_LWIP_LIB) with the two staged mDNS patches applied.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR := $(USERMOD_DIR)/../../../../../../firmware/net

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_net_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/modznet.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_http_server.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_discovery.c
SRC_USERMOD += $(ZENIBA_NET_DIR)/mdns_publish.c
SRC_USERMOD += $(ZENIBA_NET_DIR)/mdns_browse.c
SRC_USERMOD += $(USERMOD_DIR)/zdtest.c
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) -I$(USERMOD_DIR) \
	-I$(USERMOD_DIR)/../include -I$(USERMOD_DIR)/../../../lwip/include \
	-I$(ZD_LWIP_DIR)/src/include \
	-DZNET_WITH_HTTP_SERVER -DZNET_WITH_DISCOVERY -DZNHT_TEST -DZND_TEST
LDFLAGS_USERMOD += $(ZENIBA_HTTP_LIB) $(ZD_LWIP_LIB) -lpthread -ldl
