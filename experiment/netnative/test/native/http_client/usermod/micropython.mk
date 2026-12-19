# SPDX-License-Identifier: Apache-2.0
#
# N64: the badge's znet_http_client.c, modznet.c (with ZNET_WITH_HTTP),
# zeniba_ops.c and zeniba_net_ops.c unchanged, the N30 to N36 transport
# leaves over the pinned lwIP and Mbed TLS, the extracted N34 trust rules,
# and the `_zhtest` binding that plays the runtime, the real plain/TLS peers
# and the znh_service_t transport.
ZH_RUNTIME_DIR := $(ZH_WORK)/runtime
ZH_NET := $(ZH_ROOT)/firmware/net

SRC_USERMOD += $(ZH_RUNTIME_DIR)/znet_http_client.c
SRC_USERMOD += $(ZH_RUNTIME_DIR)/modznet.c
SRC_USERMOD += $(ZH_RUNTIME_DIR)/zeniba_ops.c
SRC_USERMOD += $(ZH_RUNTIME_DIR)/zeniba_net_ops.c
SRC_USERMOD += $(ZH_NET)/tcp_connect.c
SRC_USERMOD += $(ZH_NET)/tcp_rx.c
SRC_USERMOD += $(ZH_NET)/tcp_tx.c
SRC_USERMOD += $(ZH_NET)/tcp_close.c
SRC_USERMOD += $(ZH_NET)/tls_bio.c
SRC_USERMOD += $(ZH_NET)/tls_client.c
SRC_USERMOD += $(ZH_NET)/queue.c
SRC_USERMOD += $(ZH_TRUST_PURE)
SRC_USERMOD += $(USERMOD_DIR)/zhtest.c

CFLAGS_USERMOD += -std=gnu11 -Wall -Wextra -Wno-unused-parameter
CFLAGS_USERMOD += -I$(ZH_RUNTIME_DIR) -I$(ZH_NET) -I$(USERMOD_DIR)
CFLAGS_USERMOD += -I$(ZH_MPY) -I$(ZH_MPY)/ports/rp2/mbedtls
CFLAGS_USERMOD += -I$(ZH_MBED)/include -I$(ZH_MBED)/library
CFLAGS_USERMOD += -I$(ZH_OPTS) -I$(ZH_LWIP)/src/include
CFLAGS_USERMOD += -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"' -DZNET_WITH_HTTP
LDFLAGS_USERMOD += $(ZH_RUST_LIB) $(ZH_LWIP_LIB) $(ZH_MBED_LIB) -lpthread -ldl -lm
