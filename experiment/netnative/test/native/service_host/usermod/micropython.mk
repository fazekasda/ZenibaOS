# SPDX-License-Identifier: Apache-2.0
#
# N45: the production native network service (firmware/runtime/
# zeniba_net_service.c and the bindings and leaves it links) with the host
# board side `_nsvctest` and the N18 profile volume test module `_zpvtest`.
# The Rust rules, lwIP core and Mbed TLS come from static libraries built by
# run.sh, passed in the ZSVC_* variables.
ZSVC_FW := $(ZSVC_ROOT)/firmware
ZSVC_NET := $(ZSVC_FW)/net
ZSVC_RUNTIME := $(ZSVC_FW)/runtime

# The production network leaves.
SRC_USERMOD += $(ZSVC_NET)/station.c
SRC_USERMOD += $(ZSVC_NET)/ipconfig.c
SRC_USERMOD += $(ZSVC_NET)/resolver.c
SRC_USERMOD += $(ZSVC_NET)/udp.c
SRC_USERMOD += $(ZSVC_NET)/time_query.c
SRC_USERMOD += $(ZSVC_NET)/scan.c
SRC_USERMOD += $(ZSVC_NET)/scan_service.c
SRC_USERMOD += $(ZSVC_NET)/tcp_connect.c
SRC_USERMOD += $(ZSVC_NET)/tcp_rx.c
SRC_USERMOD += $(ZSVC_NET)/tcp_tx.c
SRC_USERMOD += $(ZSVC_NET)/tcp_close.c
SRC_USERMOD += $(ZSVC_NET)/tls_bio.c
SRC_USERMOD += $(ZSVC_NET)/tls_client.c
SRC_USERMOD += $(ZSVC_NET)/trust.c
SRC_USERMOD += $(ZSVC_NET)/profile_vfs.c

# The production runtime bindings, service and handover.
SRC_USERMOD += $(ZSVC_RUNTIME)/modznet.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_ops.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_ops.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_life.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_legacy.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_handover.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_wifi_native.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_service.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_net_cover.c
SRC_USERMOD += $(ZSVC_RUNTIME)/zeniba_cyw43_hook.c

# The shutdown cover's watchdog registers as plain memory.
ZSVC_FAKEHW := $(ZSVC_ROOT)/experiment/netnative/test/native/shutdown_cover/fakehw
SRC_USERMOD += $(ZSVC_FAKEHW)/znc_fake_hw.c

# The host board side and the profile volume's RAM block device module.
SRC_USERMOD += $(USERMOD_DIR)/nsvctest.c
SRC_USERMOD += $(ZSVC_ROOT)/experiment/netnative/test/profile/usermod/zpvtest/modzpvtest.c

CFLAGS_USERMOD += -std=gnu11 -I$(USERMOD_DIR) -I$(ZSVC_FW) -I$(ZSVC_NET) -I$(ZSVC_RUNTIME)
CFLAGS_USERMOD += -I$(ZSVC_FAKEHW)
CFLAGS_USERMOD += -I$(ZSVC_CYW43_DIR)/src -I$(ZSVC_LWIP_DIR)/src/include
CFLAGS_USERMOD += -I$(ZSVC_MPY)/ports/rp2/mbedtls -I$(ZSVC_MBED)/include -I$(ZSVC_MBED)/library
CFLAGS_USERMOD += -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"' -DZWN_NETERROR_FROM_LEGACY
LDFLAGS_USERMOD += $(ZSVC_RUST_LIB) $(ZSVC_LWIP_LIB) $(ZSVC_MBED_LIB)
LDFLAGS_USERMOD += -lpthread -ldl -lm -lrt -lutil -lgcc_s
