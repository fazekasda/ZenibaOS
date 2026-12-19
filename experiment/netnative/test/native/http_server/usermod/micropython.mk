# SPDX-License-Identifier: Apache-2.0
#
# N68: the badge's znet_http_server.c and modznet.c (built with
# ZNET_WITH_HTTP_SERVER), zeniba_ops.c and zeniba_net_ops.c unchanged, with
# the `_zhtest` binding that plays the runtime and the scripted transport,
# and the Rust library (ZENIBA_HTTP_LIB) of the real N67 session scheduler,
# N65 parser, N66 reply writer and the thin FFI of firmware/src/net/ffi/http_server.rs.
ZENIBA_RUNTIME_DIR := $(USERMOD_DIR)/../../../../../../firmware/runtime
ZENIBA_NET_DIR := $(USERMOD_DIR)/../../../../../../firmware/net

SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/zeniba_net_ops.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/modznet.c
SRC_USERMOD += $(ZENIBA_RUNTIME_DIR)/znet_http_server.c
SRC_USERMOD += $(USERMOD_DIR)/zhtest.c
CFLAGS_USERMOD += -I$(ZENIBA_RUNTIME_DIR) -I$(ZENIBA_NET_DIR) -I$(USERMOD_DIR) \
	-DZNET_WITH_HTTP_SERVER -DZNHT_TEST
LDFLAGS_USERMOD += $(ZENIBA_HTTP_LIB) -lpthread -ldl
