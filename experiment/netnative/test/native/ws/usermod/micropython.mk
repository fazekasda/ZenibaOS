# SPDX-License-Identifier: Apache-2.0
#
# N72: the badge's znet_ws.c and znet_http_server.c with modznet.c (built with
# ZNET_WITH_WS and ZNET_WITH_HTTP_SERVER), zeniba_ops.c and zeniba_net_ops.c
# unchanged, with the `_zhtest` binding that plays the runtime and the scripted
# transport, and the Rust library (ZENIBA_WS_LIB) of the real N67 session
# scheduler, N65 parser, N66 reply writer, N69 handshake, N70 frame reader, N71
# output and the thin FFI of ffi/http_server.rs and ffi/ws.rs.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR := $(USERMOD_DIR)/../../../../../../firmware/net

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_net_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/modznet.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_http_server.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_ws.c
SRC_USERMOD += $(USERMOD_DIR)/zhtest.c
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) -I$(USERMOD_DIR) \
	-DZNET_WITH_WHOLE_WS_TEST -DZNET_WITH_WS -DZNET_WITH_HTTP_SERVER -DZNHT_TEST
LDFLAGS_USERMOD += $(ZENIBA_WS_LIB) -lpthread -ldl
